"""Command-line entry point for the quest generation pipeline."""

from __future__ import annotations

import json as jsonlib
import sys
from pathlib import Path

import click

from questgen import __version__
from questgen.client import LLMError, client_from_config
from questgen.config import ConfigError, load_config
from questgen.content import (
    ContentError,
    StaleContentError,
    file_content_hash,
    list_episode_files,
    load_bundle,
    resolve_line_dir,
    save_episode,
    save_line,
)
from questgen.doctor import format_report, run_doctor
from questgen.jobs import JobStore
from questgen.migration import migrate_legacy_lines, write_migration_report
from questgen.publish import (
    PublishError,
    build_runtime_quest,
    publish_line,
    validate_publish,
)
from questgen.schemas import authoring_json_schemas
from questgen.store import StoreError, write_json
from questgen.tasks.english import (
    EnglishGenerationError,
    apply_english_generation,
    generate_english,
    render_english_prompt,
    validate_english_sentences,
)
from questgen.tasks.hebrew import (
    HebrewTranslationError,
    apply_hebrew_translation,
    translate_hebrew,
    validate_hebrew_sentences,
)
from questgen.tasks.quiz import (
    MAX_BUILDING_STEPS,
    QuizGenerationError,
    apply_quiz_generation,
    generate_quiz,
    validate_quizzes,
)
from questgen.tasks.summary import (
    SUPPORTED_LOCALES,
    SummaryGenerationError,
    apply_summary_generation,
    generate_summary,
    validate_summaries,
)
from questgen.validate import (
    ValidationReport,
    format_validation_report,
    validate_line_directory,
)
from questgen.vocabulary import build_vocabulary_resolver, resolve_targets
from questgen.worker import Worker


def config_option(function):
    return click.option(
        "--config",
        "config_path",
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
        help="Path to questgen.toml. Defaults to ./questgen.toml.",
    )(function)


@click.group()
@click.version_option(version=__version__, prog_name="questgen")
def cli() -> None:
    """Quest authoring and generation commands."""
    _use_utf8_console()


def _use_utf8_console() -> None:
    """Keep Hebrew job messages from crashing a Windows console.

    Python picks the legacy code page for redirected output on Windows, which
    cannot encode Hebrew.  Switch real stdout/stderr streams to UTF-8 and fall
    back to escapes for anything the terminal still cannot render.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if (stream.encoding or "").lower().replace("-", "") != "utf8":
                reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):
            continue


@cli.command()
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to questgen.toml. Defaults to ./questgen.toml.",
)
@click.option("--offline", is_flag=True, help="Skip Ollama and GPU checks.")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@click.option("--base-url", default=None, help="Override the Ollama base URL.")
@click.option(
    "--db",
    "db_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override the SQLite database path.",
)
def doctor(
    config_path: Path | None,
    offline: bool,
    as_json: bool,
    base_url: str | None,
    db_path: Path | None,
) -> None:
    """Check the local environment and required models."""
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc

    report = run_doctor(
        config,
        offline=offline,
        base_url=base_url,
        db_path=db_path,
    )

    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(format_report(report))

    if not report.ok:
        raise click.exceptions.Exit(1)


@cli.group()
def content() -> None:
    """Inspect and validate the authoring content tree."""


@content.command("validate")
@click.argument("line")
@config_option
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def content_validate(line: str, config_path: Path | None, as_json: bool) -> None:
    """Validate a quest line and its episodes.

    LINE is a quest line id under content/quest-lines/, or a path to a line
    directory or its line.json.
    """
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc

    line_dir = resolve_line_dir(config, line)
    if not line_dir.is_dir():
        raise click.ClickException(f"quest line not found: {line_dir}")

    report = validate_line_directory(line_dir)
    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(format_validation_report(report, subject=str(line_dir)))

    if not report.ok:
        raise click.exceptions.Exit(1)


@content.command("schema")
@click.option(
    "--output",
    "output_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Write line.schema.json and episode.schema.json into this directory.",
)
def content_schema(output_dir: Path | None) -> None:
    """Print or write the JSON Schemas for authoring documents."""
    schemas = authoring_json_schemas()
    if output_dir is None:
        click.echo(jsonlib.dumps(schemas, indent=2))
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas.items():
        write_json(output_dir / f"{name}.schema.json", schema)
    click.echo(f"wrote {len(schemas)} schemas to {output_dir}")


@cli.group()
def english() -> None:
    """Generate and validate English episode drafts."""


@english.command("generate")
@click.argument("target")
@click.option("--dry-run", is_flag=True, help="Print the prompt without calling a model.")
@click.option("--force", is_flag=True, help="Replace an approved English draft.")
@click.option("--max-attempts", type=int, default=None, help="Override the retry count.")
@config_option
def english_generate(
    target: str,
    dry_run: bool,
    force: bool,
    max_attempts: int | None,
    config_path: Path | None,
) -> None:
    """Generate English sentences for <line>/<episode>."""
    config = _load_config(config_path)
    bundle, episode_id = _load_episode(config, target)
    episode = bundle.episodes[episode_id]

    if episode.review.english == "approved" and not force and not dry_run:
        raise click.ClickException(
            "English is approved; pass --force to replace the baseline"
        )

    targets, target_report = _episode_targets(config, episode, for_generation=True)
    if target_report.errors:
        click.echo(format_validation_report(target_report, subject="vocabulary"))
        raise click.exceptions.Exit(1)

    if dry_run:
        click.echo(
            render_english_prompt(
                config=config,
                line=bundle.line,
                episode=episode,
                targets=targets,
                existing_keys=[sentence.key for sentence in episode.sentences],
            )
        )
        return

    try:
        client = client_from_config(config)
    except LLMError as exc:
        raise click.ClickException(str(exc)) from exc

    try:
        generation = generate_english(
            client=client,
            config=config,
            line=bundle.line,
            episode=episode,
            targets=targets,
            max_attempts=max_attempts,
        )
    except EnglishGenerationError as exc:
        click.echo(f"generation failed after {exc.attempts} attempt(s)")
        click.echo(format_validation_report(exc.report, subject="english"))
        raise click.exceptions.Exit(1) from exc

    updated_line, updated_episode = apply_english_generation(
        bundle.line,
        episode,
        generation,
        config=config,
        client=client,
    )
    try:
        episode_file = bundle.episode_path(episode_id)
        save_episode(
            updated_episode,
            episode_file,
            expected_hash=file_content_hash(episode_file),
        )
        if updated_line != bundle.line:
            save_line(
                updated_line,
                bundle.line_path,
                expected_hash=file_content_hash(bundle.line_path),
            )
    except (StaleContentError, ContentError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(
        f"generated {len(generation.sentences)} sentences in "
        f"{generation.attempts} attempt(s)"
    )
    if target_report.warnings:
        click.echo(format_validation_report(target_report, subject="vocabulary"))
    if generation.report.warnings:
        click.echo(format_validation_report(generation.report, subject="english"))


@english.command("validate")
@click.argument("target")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@config_option
def english_validate(target: str, as_json: bool, config_path: Path | None) -> None:
    """Validate the English draft for <line>/<episode>."""
    config = _load_config(config_path)
    bundle, episode_id = _load_episode(config, target)
    episode = bundle.episodes[episode_id]

    targets, target_report = _episode_targets(config, episode, for_generation=False)
    report = ValidationReport()
    report.extend(target_report.issues)
    report.extend(validate_english_sentences(episode.sentences, episode, targets).issues)

    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(format_validation_report(report, subject=f"{bundle.line.quest_line_id}/{episode_id}"))

    if not report.ok:
        raise click.exceptions.Exit(1)


@cli.group()
def hebrew() -> None:
    """Translate and validate Hebrew episode drafts."""


@hebrew.command("translate")
@click.argument("target")
@click.option(
    "--stale-only",
    is_flag=True,
    help="Translate only missing or stale sentences.",
)
@click.option("--max-attempts", type=int, default=None, help="Override the retry count.")
@config_option
def hebrew_translate(
    target: str,
    stale_only: bool,
    max_attempts: int | None,
    config_path: Path | None,
) -> None:
    """Translate English sentences for <line>/<episode> into Hebrew."""
    config = _load_config(config_path)
    bundle, episode_id = _load_episode(config, target)
    episode = bundle.episodes[episode_id]

    if episode.review.english != "approved":
        raise click.ClickException("English must be approved before Hebrew translation")

    targets, target_report = _episode_targets(config, episode, for_generation=True)
    if target_report.errors:
        click.echo(format_validation_report(target_report, subject="vocabulary"))
        raise click.exceptions.Exit(1)

    if stale_only and not any(
        sentence.variants.he is None or sentence.hebrew_stale
        for sentence in episode.sentences
    ):
        click.echo("nothing to translate")
        return

    try:
        client = client_from_config(config)
    except LLMError as exc:
        raise click.ClickException(str(exc)) from exc

    try:
        translation = translate_hebrew(
            client=client,
            config=config,
            line=bundle.line,
            episode=episode,
            targets=targets,
            stale_only=stale_only,
            max_attempts=max_attempts,
        )
    except HebrewTranslationError as exc:
        if exc.sentence_key:
            click.echo(f"translation failed for {exc.sentence_key}")
        else:
            click.echo("translation failed")
        click.echo(format_validation_report(exc.report, subject="hebrew"))
        raise click.exceptions.Exit(1) from exc

    if not translation.translated_keys:
        click.echo("nothing to translate")
        return

    updated_line, updated_episode = apply_hebrew_translation(
        bundle.line,
        episode,
        translation,
        config=config,
        client=client,
    )
    try:
        episode_file = bundle.episode_path(episode_id)
        save_episode(
            updated_episode,
            episode_file,
            expected_hash=file_content_hash(episode_file),
        )
        if updated_line != bundle.line:
            save_line(
                updated_line,
                bundle.line_path,
                expected_hash=file_content_hash(bundle.line_path),
            )
    except (StaleContentError, ContentError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(
        f"translated {len(translation.translated_keys)} sentence(s) in "
        f"{translation.attempts} model call(s)"
    )
    if target_report.warnings:
        click.echo(format_validation_report(target_report, subject="vocabulary"))


@hebrew.command("validate")
@click.argument("target")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@config_option
def hebrew_validate(target: str, as_json: bool, config_path: Path | None) -> None:
    """Validate the Hebrew draft for <line>/<episode>."""
    config = _load_config(config_path)
    bundle, episode_id = _load_episode(config, target)
    episode = bundle.episodes[episode_id]

    targets, target_report = _episode_targets(config, episode, for_generation=False)
    report = ValidationReport()
    report.extend(target_report.issues)
    report.extend(
        validate_hebrew_sentences(
            episode.sentences,
            episode,
            targets,
            require_complete=True,
        ).issues
    )

    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(
            format_validation_report(
                report,
                subject=f"{bundle.line.quest_line_id}/{episode_id}",
            )
        )

    if not report.ok:
        raise click.exceptions.Exit(1)


@cli.group()
def summary() -> None:
    """Generate and validate quest-line summaries."""


@summary.command("generate")
@click.argument("target")
@click.option(
    "--locale",
    "locale",
    type=click.Choice([*SUPPORTED_LOCALES, "both"]),
    default="both",
    show_default=True,
    help="Locale to generate.",
)
@click.option("--force", is_flag=True, help="Replace an approved summary.")
@click.option("--max-attempts", type=int, default=None, help="Override the retry count.")
@config_option
def summary_generate(
    target: str,
    locale: str,
    force: bool,
    max_attempts: int | None,
    config_path: Path | None,
) -> None:
    """Generate the summary for a quest line."""
    config = _load_config(config_path)
    bundle = _load_line(config, target)

    if bundle.line.review.summary == "approved" and not force:
        raise click.ClickException(
            "summary is approved; pass --force to replace the baseline"
        )

    locales = list(SUPPORTED_LOCALES) if locale == "both" else [locale]
    try:
        client = client_from_config(config)
    except LLMError as exc:
        raise click.ClickException(str(exc)) from exc

    updated = bundle.line
    attempts: dict[str, int] = {}
    warnings: list[tuple[str, ValidationReport]] = []
    for current_locale in locales:
        try:
            generation = generate_summary(
                client=client,
                config=config,
                line=updated,
                episodes=bundle.episodes,
                locale=current_locale,
                max_attempts=max_attempts,
            )
        except SummaryGenerationError as exc:
            click.echo(format_validation_report(exc.report, subject=f"{current_locale} summary"))
            raise click.exceptions.Exit(1) from exc

        updated = apply_summary_generation(
            updated,
            generation,
            config=config,
            client=client,
        )
        attempts[current_locale] = generation.attempts
        if generation.report.warnings:
            warnings.append((current_locale, generation.report))

    try:
        save_line(
            updated,
            bundle.line_path,
            expected_hash=file_content_hash(bundle.line_path),
        )
    except (StaleContentError, ContentError) as exc:
        raise click.ClickException(str(exc)) from exc

    for current_locale in locales:
        click.echo(
            f"generated {current_locale} summary in {attempts[current_locale]} attempt(s)"
        )
    for current_locale, report in warnings:
        click.echo(format_validation_report(report, subject=f"{current_locale} summary"))


@summary.command("validate")
@click.argument("target")
@click.option(
    "--locale",
    "locale",
    type=click.Choice([*SUPPORTED_LOCALES, "both"]),
    default="both",
    show_default=True,
    help="Locale to validate.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@config_option
def summary_validate(
    target: str,
    locale: str,
    as_json: bool,
    config_path: Path | None,
) -> None:
    """Validate the summaries for a quest line."""
    config = _load_config(config_path)
    bundle = _load_line(config, target)
    locales = list(SUPPORTED_LOCALES) if locale == "both" else [locale]

    report = validate_summaries(bundle.line, bundle.episodes, locales)

    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(format_validation_report(report, subject=bundle.line.quest_line_id))

    if not report.ok:
        raise click.exceptions.Exit(1)


@cli.group()
def quiz() -> None:
    """Generate and validate episode quizzes."""


@quiz.command("generate")
@click.argument("target")
@click.option(
    "--locale",
    "locale",
    type=click.Choice([*SUPPORTED_LOCALES, "both"]),
    default="both",
    show_default=True,
    help="Learning locale to generate.",
)
@click.option("--force", is_flag=True, help="Replace an approved quiz.")
@click.option("--max-attempts", type=int, default=None, help="Override the retry count.")
@click.option(
    "--building-steps",
    type=click.IntRange(0, MAX_BUILDING_STEPS),
    default=None,
    help="Number of runtime sentence-building steps (default: 3 or the sentence count).",
)
@config_option
def quiz_generate(
    target: str,
    locale: str,
    force: bool,
    max_attempts: int | None,
    building_steps: int | None,
    config_path: Path | None,
) -> None:
    """Generate quiz questions for <line>/<episode>."""
    config = _load_config(config_path)
    bundle, episode_id = _load_episode(config, target)
    episode = bundle.episodes[episode_id]
    locales = list(SUPPORTED_LOCALES) if locale == "both" else [locale]

    if not force:
        approved = [
            current_locale
            for current_locale in locales
            if (
                episode.review.quiz.he
                if current_locale == "he"
                else episode.review.quiz.en
            )
            == "approved"
        ]
        if approved:
            raise click.ClickException(
                f"{', '.join(approved)} quiz is approved; pass --force to replace it"
            )

    targets, target_report = _episode_targets(config, episode, for_generation=False)
    if target_report.errors:
        click.echo(format_validation_report(target_report, subject="vocabulary"))
        raise click.exceptions.Exit(1)

    steps = (
        building_steps
        if building_steps is not None
        else min(3, len(episode.sentences))
    )

    try:
        client = client_from_config(config)
    except LLMError as exc:
        raise click.ClickException(str(exc)) from exc

    updated = episode
    attempts: dict[str, int] = {}
    warnings: list[tuple[str, ValidationReport]] = []
    for current_locale in locales:
        try:
            generation = generate_quiz(
                client=client,
                config=config,
                line=bundle.line,
                episode=updated,
                locale=current_locale,
                targets=targets,
                max_attempts=max_attempts,
            )
        except QuizGenerationError as exc:
            click.echo(
                format_validation_report(
                    exc.report,
                    subject=f"{current_locale} quiz",
                )
            )
            raise click.exceptions.Exit(1) from exc

        updated = apply_quiz_generation(
            updated,
            generation,
            config=config,
            client=client,
            building_steps=steps,
        )
        attempts[current_locale] = generation.attempts
        if generation.report.warnings:
            warnings.append((current_locale, generation.report))

    try:
        episode_file = bundle.episode_path(episode_id)
        save_episode(
            updated,
            episode_file,
            expected_hash=file_content_hash(episode_file),
        )
    except (StaleContentError, ContentError) as exc:
        raise click.ClickException(str(exc)) from exc

    for current_locale in locales:
        quiz = updated.quizzes.he if current_locale == "he" else updated.quizzes.en
        click.echo(
            f"generated {current_locale} quiz with {len(quiz.questions)} questions in "
            f"{attempts[current_locale]} attempt(s)"
        )
    if target_report.warnings:
        click.echo(format_validation_report(target_report, subject="vocabulary"))
    for current_locale, report in warnings:
        click.echo(format_validation_report(report, subject=f"{current_locale} quiz"))


@quiz.command("validate")
@click.argument("target")
@click.option(
    "--locale",
    "locale",
    type=click.Choice([*SUPPORTED_LOCALES, "both"]),
    default="both",
    show_default=True,
    help="Learning locale to validate.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@config_option
def quiz_validate(
    target: str,
    locale: str,
    as_json: bool,
    config_path: Path | None,
) -> None:
    """Validate quiz questions for <line>/<episode>."""
    config = _load_config(config_path)
    bundle, episode_id = _load_episode(config, target)
    episode = bundle.episodes[episode_id]
    locales = list(SUPPORTED_LOCALES) if locale == "both" else [locale]

    targets, target_report = _episode_targets(config, episode, for_generation=False)
    report = ValidationReport()
    report.extend(target_report.issues)
    report.extend(validate_quizzes(episode, locales).issues)

    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(
            format_validation_report(
                report,
                subject=f"{bundle.line.quest_line_id}/{episode_id}",
            )
        )

    if not report.ok:
        raise click.exceptions.Exit(1)


@cli.command("worker")
@click.option("--once", is_flag=True, help="Process at most one queued job and exit.")
@click.option(
    "--poll-interval",
    type=click.FloatRange(min=0.05),
    default=1.0,
    show_default=True,
    help="Seconds to wait between queue polls.",
)
@click.option(
    "--stale-after",
    type=click.IntRange(min=0),
    default=300,
    show_default=True,
    help="Seconds without a heartbeat before a running job is failed.",
)
@click.option(
    "--concurrency",
    type=click.IntRange(min=1),
    default=1,
    show_default=True,
    help="Maximum number of running jobs.",
)
@config_option
def worker_command(
    once: bool,
    poll_interval: float,
    stale_after: int,
    concurrency: int,
    config_path: Path | None,
) -> None:
    """Process queued generation jobs."""
    import signal
    import threading

    config = _load_config(config_path)
    store = JobStore(config.resolve(config.paths.db))

    def on_event(event: str, job, message: str) -> None:
        click.echo(f"job {job.id} {job.kind} {event}: {message}")

    worker = Worker(
        config,
        store=store,
        poll_interval=poll_interval,
        stale_after_seconds=stale_after,
        max_concurrency=concurrency,
        on_event=on_event,
    )

    if once:
        store.recover_stale(stale_after_seconds=stale_after)
        job = worker.process_one()
        if job is None:
            click.echo("no queued jobs")
        elif job.state == "failed":
            raise click.exceptions.Exit(1)
        return

    stop_event = threading.Event()
    previous_handlers = {}

    def request_stop(signum, frame) -> None:
        stop_event.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)
    try:
        worker.run(stop_event=stop_event)
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


@cli.command("migrate-content")
@click.option(
    "--quests",
    "quests_root",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Legacy runtime quest tree (defaults to the configured quests path).",
)
@click.option(
    "--content",
    "content_root",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Authoring content root containing quest-lines/ (defaults to the configured content path).",
)
@click.option(
    "--db",
    "db_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Vocabulary database (defaults to the configured database path).",
)
@click.option(
    "--report",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the migration report here (defaults to docs/quest-migration-report.json).",
)
@click.option("--force", is_flag=True, help="Overwrite existing authoring lines.")
@click.option("--dry-run", is_flag=True, help="Resolve and report without writing content.")
@click.option("--no-quizzes", is_flag=True, help="Do not generate quiz drafts.")
@click.option(
    "--no-draft-vocabulary",
    is_flag=True,
    help="Report unresolved vocabulary targets without creating draft lemmas.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@config_option
def migrate_content_command(
    quests_root: Path | None,
    content_root: Path | None,
    db_path: Path | None,
    report: Path | None,
    force: bool,
    dry_run: bool,
    no_quizzes: bool,
    no_draft_vocabulary: bool,
    as_json: bool,
    config_path: Path | None,
) -> None:
    """Import legacy quests/ content into the authoring content tree."""
    config = _load_config(config_path)
    result = migrate_legacy_lines(
        config,
        quests_root=quests_root,
        content_root=content_root,
        db_path=db_path,
        force=force,
        dry_run=dry_run,
        generate_quizzes=not no_quizzes,
        create_vocabulary_drafts=not no_draft_vocabulary,
    )

    if not dry_run:
        report_path = (
            Path(report).expanduser()
            if report is not None
            else config.root / "docs" / "quest-migration-report.json"
        )
        write_migration_report(report_path, result)

    if as_json:
        click.echo(jsonlib.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return
    click.echo(result.format_summary())
    if not dry_run:
        click.echo(f"report: {report_path}")


@cli.command("publish")
@click.argument("line")
@click.option(
    "--allow-reorder",
    is_flag=True,
    help="Permit reordering published episodes (explicit republish).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Validate and print the runtime JSON without writing anything.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@config_option
def publish_command(
    line: str,
    allow_reorder: bool,
    dry_run: bool,
    as_json: bool,
    config_path: Path | None,
) -> None:
    """Publish an approved quest line into quests/."""
    config = _load_config(config_path)
    bundle = _load_line(config, line)
    report = validate_publish(config, bundle, allow_reorder=allow_reorder)
    if report.errors:
        if as_json:
            click.echo(jsonlib.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            click.echo(format_validation_report(report, subject="publish"), err=True)
        raise click.exceptions.Exit(1)

    if dry_run:
        payload = build_runtime_quest(bundle)
        click.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2))
        return

    try:
        result = publish_line(config, line, allow_reorder=allow_reorder)
    except PublishError as exc:
        if as_json:
            click.echo(jsonlib.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            click.echo(str(exc), err=True)
        raise click.exceptions.Exit(1) from exc

    if as_json:
        click.echo(
            jsonlib.dumps(
                {
                    "ok": True,
                    "quest_id": result.quest_id,
                    "path": str(result.path),
                    "snapshot": str(result.snapshot_path) if result.snapshot_path else None,
                    "generated_at": result.generated_at,
                },
                ensure_ascii=False,
            )
        )
        return
    click.echo(f"published {result.quest_id} -> {result.path}")
    if result.snapshot_path is not None:
        click.echo(f"snapshot: {result.snapshot_path}")


def _load_config(config_path: Path | None):
    try:
        return load_config(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc


def _load_line(config, target: str):
    line_dir = resolve_line_dir(config, target)
    if not line_dir.is_dir():
        raise click.ClickException(f"quest line not found: {line_dir}")
    try:
        return load_bundle(line_dir)
    except StoreError as exc:
        raise click.ClickException(str(exc)) from exc


def _load_episode(config, target: str):
    if "/" not in target:
        raise click.ClickException("expected <line>/<episode>, for example garden-adventure/ep01")

    line_ref, episode_ref = target.rsplit("/", 1)
    line_dir = resolve_line_dir(config, line_ref)
    if not line_dir.is_dir():
        raise click.ClickException(f"quest line not found: {line_dir}")

    try:
        bundle = load_bundle(line_dir)
    except StoreError as exc:
        raise click.ClickException(str(exc)) from exc

    episode_files = list_episode_files(line_dir)
    for candidate in (episode_ref, f"{bundle.line.quest_line_id}-{episode_ref}"):
        if candidate in episode_files:
            return bundle, candidate
    raise click.ClickException(f"episode not found in {line_dir}: {episode_ref}")


def _episode_targets(config, episode, *, for_generation: bool):
    if not episode.targets:
        return [], ValidationReport()

    resolver = build_vocabulary_resolver(config)
    if resolver is None:
        report = ValidationReport()
        message = (
            f"vocabulary database not found: {config.resolve(config.paths.db)}"
        )
        if for_generation:
            report.error("vocabulary_unavailable", message)
        else:
            report.warning("vocabulary_unavailable", message)
        return [], report

    try:
        return resolve_targets(resolver, [target.sense_id for target in episode.targets])
    finally:
        resolver.close()


if __name__ == "__main__":
    cli()
