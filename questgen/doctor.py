"""Environment checks for the quest generation pipeline."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from questgen.client import LLMClient, OllamaClient
from questgen.config import Config

REQUIRED_PACKAGES = ("pydantic", "tenacity", "requests", "click", "jinja2", "wordfreq")

REQUIRED_TABLES = (
    "languages",
    "word_type",
    "lemma",
    "lemma_form",
    "sense",
    "sense_translation",
    "pet_types",
    "pets",
)

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"
STATUS_SKIP = "skip"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    message: str
    detail: str | None = None


@dataclass(frozen=True)
class DoctorReport:
    results: tuple[CheckResult, ...]

    @property
    def ok(self) -> bool:
        return not any(result.status == STATUS_FAIL for result in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": [asdict(result) for result in self.results],
        }


def run_doctor(
    config: Config,
    *,
    offline: bool = False,
    base_url: str | None = None,
    db_path: str | Path | None = None,
    client: LLMClient | None = None,
) -> DoctorReport:
    """Run all environment checks and return a report.

    ``offline`` skips the Ollama and GPU checks so the command can run in CI or
    on a machine without a model server.
    """
    results: list[CheckResult] = [
        _check_python(),
        _check_config(config),
        *_check_packages(),
        *_check_paths(config),
        _check_database(config, db_path),
        _check_provider(config),
    ]

    if offline:
        results.append(CheckResult("ollama", STATUS_SKIP, "offline mode"))
        results.append(CheckResult("gpu", STATUS_SKIP, "offline mode"))
        return DoctorReport(tuple(results))

    if config.llm.provider == "ollama":
        results.append(_check_ollama(config, client=client, base_url=base_url))
    else:
        results.append(CheckResult("ollama", STATUS_SKIP, "provider is not ollama"))
    results.append(_check_gpu())
    return DoctorReport(tuple(results))


def format_report(report: DoctorReport) -> str:
    lines = []
    for result in report.results:
        lines.append(f"[{result.status.upper():4}] {result.name}: {result.message}")
        if result.detail:
            lines.append(f"       {result.detail}")
    return "\n".join(lines)


def _check_python() -> CheckResult:
    version = platform.python_version()
    major, minor = (int(part) for part in platform.python_version_tuple()[:2])
    if (major, minor) >= (3, 12):
        return CheckResult("python", STATUS_OK, version)
    return CheckResult("python", STATUS_FAIL, f"{version}; Python 3.12 or newer is required")


def _check_config(config: Config) -> CheckResult:
    if config.config_path is None:
        return CheckResult(
            "config",
            STATUS_WARN,
            "questgen.toml not found; using built-in defaults",
        )
    return CheckResult("config", STATUS_OK, str(config.config_path))


def _check_packages() -> list[CheckResult]:
    results = []
    for name in REQUIRED_PACKAGES:
        try:
            version = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            results.append(CheckResult(f"package:{name}", STATUS_FAIL, "not installed"))
        else:
            results.append(CheckResult(f"package:{name}", STATUS_OK, version))
    return results


def _check_paths(config: Config) -> list[CheckResult]:
    specs = (
        ("content", config.paths.content, STATUS_WARN),
        ("quests", config.paths.quests, STATUS_FAIL),
        ("prompts", config.paths.prompts, STATUS_WARN),
        ("runs", config.paths.runs, STATUS_WARN),
    )
    results = []
    for label, raw_path, missing_status in specs:
        path = config.resolve(raw_path)
        if not path.exists():
            ancestor = path.parent
            while not ancestor.exists() and ancestor != ancestor.parent:
                ancestor = ancestor.parent
            if not ancestor.exists() or not _is_writable_dir(ancestor):
                results.append(
                    CheckResult(
                        label,
                        STATUS_FAIL,
                        f"missing directory and no writable parent: {path}",
                    )
                )
            else:
                results.append(
                    CheckResult(label, missing_status, f"does not exist yet: {path}")
                )
            continue

        if not path.is_dir():
            results.append(CheckResult(label, STATUS_FAIL, f"not a directory: {path}"))
            continue
        if not _is_writable_dir(path):
            results.append(CheckResult(label, STATUS_FAIL, f"not writable: {path}"))
            continue
        results.append(CheckResult(label, STATUS_OK, f"writable: {path}"))
    return results


def _check_database(config: Config, db_path: str | Path | None) -> CheckResult:
    path = Path(db_path) if db_path is not None else config.paths.db
    path = config.resolve(path)

    if not path.is_file():
        return CheckResult(
            "database",
            STATUS_FAIL,
            f"not found: {path}",
            detail="run scripts/db_init.py or set SQLITE_DB_PATH",
        )

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        names = {str(row[0]) for row in rows}
    except sqlite3.Error as exc:
        return CheckResult("database", STATUS_FAIL, f"cannot open {path}: {exc}")
    finally:
        if connection is not None:
            connection.close()

    missing = [table for table in REQUIRED_TABLES if table not in names]
    if missing:
        return CheckResult(
            "database",
            STATUS_FAIL,
            f"missing tables: {', '.join(missing)}",
            detail=f"database: {path}",
        )
    return CheckResult("database", STATUS_OK, f"required tables present: {path}")


def _check_provider(config: Config) -> CheckResult:
    if config.llm.provider == "ollama":
        return CheckResult("provider", STATUS_OK, "ollama")
    return CheckResult(
        "provider",
        STATUS_FAIL,
        f"unsupported provider: {config.llm.provider}",
        detail="only 'ollama' is implemented in this phase",
    )


def _check_ollama(
    config: Config,
    *,
    client: LLMClient | None,
    base_url: str | None,
) -> CheckResult:
    endpoint = (base_url or config.llm.base_url).rstrip("/")
    if client is None:
        client = OllamaClient(
            base_url=endpoint,
            timeout_seconds=min(config.llm.timeout_seconds, 10.0),
            max_retries=0,
        )

    try:
        models = client.list_models()
    except Exception as exc:
        message = str(exc)
        if message.startswith("cannot reach Ollama"):
            return CheckResult("ollama", STATUS_FAIL, message)
        return CheckResult("ollama", STATUS_FAIL, f"unreachable at {endpoint}: {message}")

    installed = {_normalize_model_name(model.name) for model in models}
    missing = [
        model for model in config.models.required() if _normalize_model_name(model) not in installed
    ]
    if missing:
        return CheckResult(
            "ollama",
            STATUS_FAIL,
            f"missing models: {', '.join(missing)}",
            detail="run: ollama pull " + " ".join(missing),
        )

    return CheckResult(
        "ollama",
        STATUS_OK,
        f"reachable at {endpoint}; {len(models)} model(s) installed",
    )


def _check_gpu() -> CheckResult:
    if shutil.which("nvidia-smi") is None:
        return CheckResult(
            "gpu",
            STATUS_WARN,
            "nvidia-smi not found; generation will use CPU",
        )

    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult("gpu", STATUS_WARN, f"could not query GPU: {exc}")

    output = (result.stdout or "").strip()
    if result.returncode != 0 or not output:
        error = (result.stderr or "").strip()
        return CheckResult("gpu", STATUS_WARN, f"nvidia-smi failed: {error or 'no output'}")
    return CheckResult("gpu", STATUS_OK, output.splitlines()[0])


def _normalize_model_name(name: str) -> str:
    name = name.strip()
    return name if ":" in name else f"{name}:latest"


def _is_writable_dir(path: Path) -> bool:
    try:
        with tempfile.NamedTemporaryFile(prefix=".questgen-doctor-", dir=path, delete=True):
            return True
    except OSError:
        return False


__all__ = [
    "CheckResult",
    "DoctorReport",
    "format_report",
    "run_doctor",
]
