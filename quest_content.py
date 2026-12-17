import json
import logging
import os
import re
from pathlib import Path

# Vocabulary-resolution logging is opt-in.  Importing this module used to create
# vocab_resolution.log as a side effect, which polluted test runs and the repo.
# Set DISTANTLIFE_VOCAB_LOG=vocab_resolution.log to enable it.
logger = logging.getLogger("distantlife.vocab")
_vocab_log_path = (os.environ.get("DISTANTLIFE_VOCAB_LOG") or "").strip()
if _vocab_log_path and _vocab_log_path.lower() not in {"0", "false", "no", "off", "none"}:
    if not any(isinstance(handler, logging.FileHandler) for handler in logger.handlers):
        fh = logging.FileHandler(_vocab_log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(fh)
    logger.setLevel(logging.INFO)
else:
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    logger.setLevel(logging.WARNING)


REQUIRED_QUEST_KEYS = {
    "meta",
    "quest_id",
    "locales",
}

REQUIRED_EPISODE_KEYS = {
    "episode_id",
    "title",
    "story_sentences",
    "quiz",
}

DEFAULT_PASS_THRESHOLD = 0.85
CANONICAL_QUEST_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SUPPORTED_QUESTION_TYPES = {
    "cloze",
    "multiple_choice",
    "definition",
    "reorder",
    "count_sequence",
}


def get_quest_file_path(quest_id, root_dir="quests"):
    """Locate the combined quest JSON for a given quest_id under root_dir.

    Searches for files matching "**/{quest_id}.json" and returns the first match.
    Raises FileNotFoundError if not found.
    """
    root = Path(root_dir)
    matches = [
        path
        for path in root.rglob(f"{quest_id}.json")
        if path.is_file() and path.parent.name == quest_id
    ]
    if not matches:
        raise FileNotFoundError(f"Quest file for '{quest_id}' not found under {root_dir}")
    return sorted(matches)[0]


def list_quest_ids(root_dir="quests"):
    """List discoverable quest IDs by looking for combined quest files.

    Only canonical dash-case IDs are returned. Legacy underscore IDs are
    ignored, so they never appear as duplicate entries on the quest board.
    """
    root = Path(root_dir)
    if not root.exists():
        return []
    # Find only canonical quest files: <quest_folder>/<quest_id>.json
    files = [
        p
        for p in root.rglob("*.json")
        if p.is_file()
        and p.parent.name == p.stem
        and CANONICAL_QUEST_ID.fullmatch(p.stem)
    ]
    # Return unique stems
    ids = sorted({p.stem for p in files})
    return ids


def load_quest_content(quest_id, locale=None, root_dir="quests"):
    """
    Load combined quest content for a quest_id. The combined file contains all locales.

    Args:
        quest_id: identifier for the quest (matches filename without .json)
        locale: ignored at load time (kept for compatibility with callers)
        root_dir: quest directory root
    Returns:
        dict: combined quest content loaded from JSON
    Raises: FileNotFoundError if the quest file does not exist
    """
    quest_path = get_quest_file_path(quest_id, root_dir=root_dir)
    with quest_path.open("r", encoding="utf-8") as file_obj:
        return json.load(file_obj)


def get_locale_view(quest_obj, locale):
    """Return a localized view of a combined quest object.

    The returned view matches the previous per-locale quest shape expected by templates and routes:
    - meta, quest_id, unlock_cost, quest_line_id, allowed_pet_type_ids
    - title, summary, locale, theme
    - episodes: list of episode objects for that locale
    """
    locales = quest_obj.get("locales")
    if not isinstance(locales, dict):
        raise ValueError("Quest object missing 'locales' mapping")
    locale_data = locales.get(locale)
    if not locale_data:
        raise ValueError(f"Locale '{locale}' not found in quest '{quest_obj.get('quest_id')}'")
    view = {
        "meta": quest_obj.get("meta"),
        "quest_id": quest_obj.get("quest_id"),
        "unlock_cost": quest_obj.get("unlock_cost"),
        "quest_line_id": quest_obj.get("quest_line_id"),
        "allowed_pet_type_ids": quest_obj.get("allowed_pet_type_ids", []),
        "pass_threshold": quest_obj.get("pass_threshold"),
        "title": locale_data.get("title"),
        "summary": locale_data.get("summary"),
        "locale": locale_data.get("locale", locale),
        "theme": locale_data.get("theme"),
        "episodes": locale_data.get("episodes", []),
    }
    return view


def _prefers_vocalized_forms(db, language_id):
    """Return True when display forms in this language use vowel marks."""
    row = db.execute(
        "SELECT charcode FROM languages WHERE id = ? LIMIT 1",
        (int(language_id),),
    ).fetchone()
    return bool(row and str(row["charcode"]).lower() == "he")


def _select_form(rows, prefer_vocalized=False):
    """Pick the best display form from lemma_form rows."""
    from normalization import has_nikkud

    if prefer_vocalized:
        for row in rows:
            value = row["value"]
            if value and not int(row["is_primary"] or 0) and has_nikkud(value):
                return value

    for row in rows:
        if int(row["is_primary"] or 0) == 1 and row["value"]:
            return row["value"]

    for row in rows:
        if row["value"]:
            return row["value"]

    return None


def _form_for_sense(db, sense_id, language_id, prefer_vocalized=False):
    """Return the display form for a sense in a language, or None."""
    rows = db.execute(
        """
        SELECT lf.value, lf.is_primary
        FROM sense s
        JOIN lemma_form lf ON lf.lemma_id = s.lemma_id AND lf.language_id = ?
        WHERE s.id = ?
        ORDER BY lf.is_primary DESC, lf.id ASC
        """,
        (int(language_id), int(sense_id)),
    ).fetchall()
    return _select_form(rows, prefer_vocalized)


def _sense_language_id(db, sense_id):
    """Return the language ID of the lemma owning a sense, or None."""
    row = db.execute(
        """
        SELECT l.language_id
        FROM sense s
        JOIN lemma l ON l.id = s.lemma_id
        WHERE s.id = ?
        LIMIT 1
        """,
        (int(sense_id),),
    ).fetchone()
    return int(row["language_id"]) if row is not None else None


def _first_translated_sense(db, sense_id, language_id):
    """Return the first sense linked to sense_id in the requested language."""
    from lexicon import get_sense_translations

    translations = get_sense_translations(db, int(sense_id), int(language_id))
    if not translations:
        return None
    return int(translations[0]["sense_id"])


def _resolve_vocabulary_target(db, target, learning_lang_id):
    """Resolve a quest target to ``(sense_id, surface_text)``.

    Numeric targets are canonical sense IDs; legacy word IDs and lemma IDs are
    still accepted through ``resolve_canonical_sense_id``. Text targets are
    matched against surface forms.
    """
    from helpers import resolve_canonical_sense_id

    if isinstance(target, int):
        return resolve_canonical_sense_id(target), None
    if isinstance(target, str) and target.strip().isdigit():
        return resolve_canonical_sense_id(int(target.strip())), None

    text = str(target or "").strip()
    if not text:
        return None, None

    result = db.execute(
        """
        SELECT lf.lemma_id
        FROM lemma_form lf
        WHERE lf.language_id = ? AND LOWER(lf.value) = LOWER(?)
        ORDER BY lf.is_primary DESC, lf.id ASC
        LIMIT 1
        """,
        (int(learning_lang_id), text),
    ).fetchone()
    if result is None:
        result = db.execute(
            """
            SELECT lf.lemma_id
            FROM lemma_form lf
            WHERE LOWER(lf.value) = LOWER(?)
            ORDER BY lf.is_primary DESC, lf.id ASC
            LIMIT 1
            """,
            (text,),
        ).fetchone()
    if result is None:
        return None, text

    sense = db.execute(
        "SELECT id FROM sense WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
        (int(result["lemma_id"]),),
    ).fetchone()
    return (int(sense["id"]) if sense is not None else None), text


def get_vocabulary_with_translations(vocabulary_targets, learning_lang_id, preferred_lang_id):
    """
    Get vocabulary targets with translations using the sense-based schema.

    Targets may be sense IDs (preferred), legacy word IDs, lemma IDs, or
    surface text. Each target resolves to a sense, then maps into the
    learner's language through ``sense_translation``. This makes content
    authored from either language side resolve correctly in both directions.

    Args:
        vocabulary_targets: list of sense IDs or surface forms
        learning_lang_id: language ID of the learning language
        preferred_lang_id: language ID of the preferred (native) language

    Returns:
        list of dicts with 'word' (learning lang) and 'translation' (preferred lang)
    """
    from connections import get_db_connection

    db = get_db_connection()
    logger.info(
        "get_vocabulary_with_translations called: targets=%s learning_lang_id=%s preferred_lang_id=%s",
        vocabulary_targets,
        learning_lang_id,
        preferred_lang_id,
    )

    prefer_vocalized = _prefers_vocalized_forms(db, learning_lang_id)
    vocabulary_with_translations = []

    for target in vocabulary_targets:
        sense_id, surface_text = _resolve_vocabulary_target(db, target, learning_lang_id)
        word = None
        translation = None

        if sense_id is not None:
            sense_language_id = _sense_language_id(db, sense_id)

            if sense_language_id == learning_lang_id:
                learning_sense_id = sense_id
            else:
                learning_sense_id = _first_translated_sense(db, sense_id, learning_lang_id)

            if learning_sense_id is not None:
                word = _form_for_sense(db, learning_sense_id, learning_lang_id, prefer_vocalized)

            if sense_language_id == preferred_lang_id:
                translation = _form_for_sense(db, sense_id, preferred_lang_id)
            else:
                preferred_sense_id = _first_translated_sense(db, sense_id, preferred_lang_id)
                if preferred_sense_id is not None:
                    translation = _form_for_sense(db, preferred_sense_id, preferred_lang_id)

            if word is None and surface_text:
                # Fall back to the authored surface form before showing an ID.
                word = surface_text

            if word is None:
                # Keep bad references visible instead of silently dropping them.
                word = f"#{int(sense_id)}"
                logger.warning(
                    "Vocabulary target %s has no form in learning language %s",
                    target,
                    learning_lang_id,
                )
        elif surface_text:
            word = surface_text

        if word is None:
            word = "?"

        vocabulary_with_translations.append(
            {
                "word": word,
                "translation": translation or "?",
            }
        )
        logger.info(
            "Result for target=%s: sense_id=%s word=%s translation=%s",
            target,
            sense_id,
            word,
            translation or "?",
        )

    return vocabulary_with_translations


def _resolve_vocabulary_target_ids(vocabulary_targets, learning_lang_id):
    """
    Resolve vocabulary target IDs from a list of targets that may include lemma IDs or surface forms.

    Args:
            vocabulary_targets: list of targets which can be integers (lemma IDs) or strings (surface forms)
            learning_lang_id: language ID of the learning language for resolving surface forms
    Returns:
        list of resolved lemma IDs corresponding to the vocabulary targets
    """
    from connections import get_db_connection

    db = get_db_connection()
    resolved_ids = []

    for target in vocabulary_targets or []:
        if isinstance(target, int):
            resolved_ids.append(int(target))
            continue

        if isinstance(target, str) and target.strip().isdigit():
            resolved_ids.append(int(target.strip()))
            continue

        if not isinstance(target, str):
            target = str(target)

        result = db.execute(
            """
            SELECT lf.lemma_id
            FROM lemma_form lf
            WHERE lf.language_id = ? AND LOWER(lf.value) = LOWER(?)
            LIMIT 1
            """,
            (learning_lang_id, target),
        ).fetchone()
        if result is not None:
            resolved_ids.append(int(result["lemma_id"]))

    return resolved_ids


def _coerce_pass_threshold(value):
    """Return a 0..1 quiz pass threshold, or ``None`` when invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except (TypeError, ValueError):
            return None
    if not isinstance(value, (int, float)):
        return None
    value = float(value)
    if value < 0 or value > 1:
        return None
    return value


def resolve_pass_threshold(quest, episode, default=DEFAULT_PASS_THRESHOLD):
    """Resolve the pass threshold from episode override, line, then default."""
    for candidate in (episode.get("pass_threshold"), quest.get("pass_threshold")):
        threshold = _coerce_pass_threshold(candidate)
        if threshold is not None:
            return threshold
    fallback = _coerce_pass_threshold(default)
    return DEFAULT_PASS_THRESHOLD if fallback is None else fallback


def quiz_attempt_passed(score, total, threshold):
    """Return True when a quiz score reaches the threshold."""
    try:
        score = int(score)
        total = int(total)
        threshold = float(threshold)
    except (TypeError, ValueError):
        return False
    if total <= 0:
        return False
    return (score / total) >= threshold - 1e-9


def get_episode_unlock_state(user_id, quest_metadata, episode, *, now=None):
    """Return whether an episode is unlocked by progression and cooldown.

    The first episode of a line is always available.  Later episodes require
    the previous episode to be completed and the per-line cooldown to have
    elapsed.  Admins bypass both progression gates.
    """
    from helpers import (
        format_quest_unlock_delay,
        get_quest_cooldown,
        has_completed_episode,
        is_admin,
    )

    quest_id = quest_metadata.get("quest_id")
    quest_line_id = quest_metadata.get("quest_line_id") or quest_id
    previous_id = episode.get("previous_episode_id")

    if is_admin():
        return {
            "unlocked": True,
            "reason": "admin_bypass",
            "previous_episode_id": previous_id,
            "next_unlock_at": None,
            "remaining_seconds": 0,
            "remaining_label": "",
            "message": "",
        }

    # Completed episodes stay replayable even while the line cooldown is
    # active, so learners can revisit a story or retake its quiz.
    if has_completed_episode(user_id, quest_id, episode.get("episode_id")):
        return {
            "unlocked": True,
            "reason": "completed",
            "previous_episode_id": previous_id,
            "next_unlock_at": None,
            "remaining_seconds": 0,
            "remaining_label": "",
            "message": "",
        }

    if previous_id and not has_completed_episode(user_id, quest_id, previous_id):
        return {
            "unlocked": False,
            "reason": "previous_incomplete",
            "previous_episode_id": previous_id,
            "next_unlock_at": None,
            "remaining_seconds": 0,
            "remaining_label": "",
            "message": "Complete the previous episode to unlock this one.",
        }

    if previous_id:
        cooldown = get_quest_cooldown(user_id, quest_line_id, now=now)
        if cooldown["remaining_seconds"] > 0:
            label = format_quest_unlock_delay(cooldown["remaining_seconds"])
            return {
                "unlocked": False,
                "reason": "cooldown",
                "previous_episode_id": previous_id,
                "next_unlock_at": cooldown["next_unlock_at"],
                "remaining_seconds": cooldown["remaining_seconds"],
                "remaining_label": label,
                "message": f"Next episode unlocks in {label}.",
            }

    return {
        "unlocked": True,
        "reason": None,
        "previous_episode_id": previous_id,
        "next_unlock_at": None,
        "remaining_seconds": 0,
        "remaining_label": "",
        "message": "",
    }


def get_quest_board_entries(user_id, locale="en", root_dir="quests", *, now=None):
    """
    Get quest board entries for a user, determining availability based on their active pet and owned pets.
    Args:
        user_id: ID of the user for whom to get quest entries
        locale: language code for quest content
        root_dir: root directory where quest JSON files are stored
    Returns:
        list of dicts, each containing quest details and availability state
    """
    from helpers import (
        format_quest_unlock_delay,
        get_active_pet_for_user,
        get_lock_icon_class,
        get_owned_pet_type_ids_for_user,
        get_pet_type_info,
        get_quest_cooldown,
        has_completed_episode,
        is_admin,
    )

    active_pet = get_active_pet_for_user(user_id)
    active_pet_type_id = active_pet["type_id"] if active_pet else None
    owned_pet_type_ids = set(get_owned_pet_type_ids_for_user(user_id))
    admin_bypass = is_admin()

    allowed_pet_labels = {
        1: "Dragon",
        6: "Genie",
        10: "Faun",
        16: "Cyclops",
        26: "Cerberus",
    }

    entries = []
    for quest_id in list_quest_ids(root_dir=root_dir):
        quest_obj = load_quest_content(quest_id, root_dir=root_dir)
        try:
            quest = get_locale_view(quest_obj, locale)
        except Exception:
            # Skip quests that don't have the requested locale
            continue
        allowed_pet_type_ids = quest.get("allowed_pet_type_ids", [])

        animal_id = int(allowed_pet_type_ids[0]) if allowed_pet_type_ids else None
        pet_type = get_pet_type_info(animal_id)
        animal_name = (
            (pet_type or {}).get("pet_type")
            or allowed_pet_labels.get(animal_id)
            or ("All pets" if animal_id is None else f"Pet type {animal_id}")
        )
        animal_image = ((pet_type or {}).get("imgsrc") or "").lstrip("/")

        if not allowed_pet_type_ids:
            allowed_pet_label = "All pets"
        else:
            allowed_pet_label = ", ".join(
                allowed_pet_labels.get(int(pet_type_id), f"Pet type {pet_type_id}")
                for pet_type_id in allowed_pet_type_ids
            )

        # Determine if the quest is switchable based on owned pets and allowed pets
        switchable = bool(
            allowed_pet_type_ids
            and owned_pet_type_ids.intersection(
                set(int(pet_type_id) for pet_type_id in allowed_pet_type_ids)
            )
        )

        if active_pet_type_id is None:
            state = "locked"
            lock_reason_label = (
                "Adopt a pet to start quests"
                if not switchable
                else f"Available if you switch to {allowed_pet_label}"
            )
        elif (
            admin_bypass
            or not allowed_pet_type_ids
            or active_pet_type_id in allowed_pet_type_ids
        ):
            state = "available"
            switchable = False
            lock_reason_label = ""
        else:
            state = "locked"
            if switchable:
                lock_reason_label = f"Available if you switch to {allowed_pet_label}"
            else:
                lock_reason_label = f"Requires {allowed_pet_label}"

        episodes = [
            episode
            for episode in quest.get("episodes", [])
            if isinstance(episode, dict) and episode.get("episode_id")
        ]
        completed_count = sum(
            1
            for episode in episodes
            if has_completed_episode(user_id, quest_id, episode["episode_id"])
        )
        next_episode = next(
            (
                episode
                for episode in episodes
                if not has_completed_episode(
                    user_id, quest_id, episode["episode_id"]
                )
            ),
            None,
        )
        next_index = (
            episodes.index(next_episode) if next_episode is not None else None
        )
        quest_line_id = quest.get("quest_line_id") or quest_id
        cooldown = get_quest_cooldown(user_id, quest_line_id, now=now)
        cooldown_seconds = int(cooldown["remaining_seconds"] or 0)
        cooldown_label = format_quest_unlock_delay(cooldown_seconds)

        if state != "available":
            availability = "locked"
        elif next_episode is None:
            availability = "complete"
        elif next_index == 0 or admin_bypass or cooldown_seconds <= 0:
            availability = "available"
        else:
            availability = "cooldown"

        episode_count = len(episodes)
        progress_percent = (
            round(completed_count * 100 / episode_count) if episode_count else 0
        )
        locked = availability in ("locked", "cooldown")

        # Add the quest entry with all relevant details and computed state
        entries.append(
            {
                "quest_id": quest["quest_id"],
                "title": quest["title"],
                "summary": quest["summary"],
                "quest_line_id": quest.get("quest_line_id"),
                "allowed_pet_type_ids": allowed_pet_type_ids,
                "allowed_pet_label": allowed_pet_label,
                "animal_id": animal_id,
                "animal_name": animal_name,
                "animal_image": animal_image,
                "episode_count": episode_count,
                "completed_count": completed_count,
                "progress_percent": progress_percent,
                "next_episode_id": (
                    next_episode.get("episode_id") if next_episode else None
                ),
                "next_episode_title": (
                    next_episode.get("title") if next_episode else None
                ),
                "cooldown_remaining_seconds": cooldown_seconds,
                "cooldown_label": cooldown_label,
                "next_unlock_at": cooldown["next_unlock_at"],
                "availability": availability,
                "locked": locked,
                "lock_icon_class": get_lock_icon_class(locked),
                "state": state,
                "switchable": switchable,
                "lock_reason_label": lock_reason_label,
            }
        )

    return [entry for entry in entries if entry.get("episode_count", 0) > 0]


def _has_gender_variants(value):
    """
    Check that a story sentence has both usable gender variants.

    Published pipeline content stores both ``male`` and ``female``.  Legacy
    content may still contain a ``neutral`` key, but it is ignored: a sentence
    is valid only when both gender variants are present and non-empty.

    Args:
        value: the value to check, which must be a dict with gender variants
    Returns:
        bool: True if the value has non-empty male and female variants
    """
    if not isinstance(value, dict):
        return False
    return all(
        isinstance(value.get(gender), str) and bool(value[gender].strip())
        for gender in ("male", "female")
    )


def _validate_optional_threshold(value, location):
    """Return an error message for an invalid optional pass threshold."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"pass_threshold must be a number between 0 and 1 in {location}"
    if value < 0 or value > 1:
        return f"pass_threshold must be between 0 and 1 in {location}"
    return None


def _validate_question_shape(question, episode_id, question_index):
    """
    Validate the shape of a quiz question based on its type and required fields.
    Args:
        question: dict representing the quiz question
        episode_id: ID of the episode for error reporting
        question_index: index of the question within the episode for error reporting
    Returns:
        list of error messages (empty if no errors)
    """

    errors = []
    location = f"episode '{episode_id}', question {question_index}"

    # Validate that 'type' field is present and supported
    q_type = question.get("type")
    if q_type not in SUPPORTED_QUESTION_TYPES:
        errors.append(f"Unsupported question type in {location}: {q_type}")
        return errors

    # Validate required fields based on question type
    # For cloze questions, sentence_id and answer are required.
    if q_type == "cloze":
        sentence_id = question.get("sentence_id")
        if not isinstance(sentence_id, str) or not sentence_id.strip():
            errors.append(f"Missing or invalid cloze sentence_id in {location}")

        if not isinstance(question.get("answer"), str) or not question.get("answer").strip():
            errors.append(f"Missing or invalid cloze answer in {location}")

    # Additional validation for other question types can be added here as needed.
    elif q_type in ("multiple_choice", "definition"):
        options = question.get("options")
        answer = question.get("answer")
        if not isinstance(options, list) or len(options) < 2:
            errors.append(
                f"{q_type} options must be a list with at least 2 entries in {location}"
            )
        if answer not in options:
            errors.append(
                f"{q_type} answer must be one of the provided options in {location}"
            )

    # Additional question types like reorder and count_sequence
    # can be validated here as needed.
    elif q_type == "reorder":
        items = question.get("items")
        correct_order = question.get("correct_order")

        if not isinstance(items, list) or len(items) < 2:
            errors.append(f"reorder items must be a list with at least 2 entries in {location}")

        if not isinstance(correct_order, list) or len(correct_order) != len(items or []):
            errors.append(
                f"reorder correct_order must be a list matching items length in {location}"
            )
        else:
            expected = list(range(1, len(items) + 1))
            if sorted(correct_order) != expected:
                errors.append(f"reorder correct_order must contain 1..N exactly once in {location}")

    elif q_type == "count_sequence":
        options = question.get("options")
        answer = question.get("answer")

        if (
            not isinstance(options, list)
            or len(options) < 2
            or any(not isinstance(option, list) or len(option) < 2 for option in options)
        ):
            errors.append(
                "count_sequence options must be a list of at least 2 ordered "
                f"lists in {location}"
            )

        if not isinstance(answer, list) or len(answer) < 2:
            errors.append(
                f"count_sequence answer must be a list with at least 2 entries in {location}"
            )
        elif isinstance(options, list) and answer not in options:
            errors.append(
                f"count_sequence answer must match one of the ordered options in {location}"
            )

    return errors


def validate_quest_content(quest):
    """
    Validate the structure and content of a quest dict against expected schema.
    Args:
        quest: dict representing the quest content
    Returns:
        list of error messages (empty if no errors)
    """
    errors = []

    # Top-level combined quest shape
    if not isinstance(quest, dict):
        return ["Quest must be a JSON object"]

    # Check meta
    meta = quest.get("meta")
    if not isinstance(meta, dict):
        errors.append("meta must be an object")
    else:
        if meta.get("generator") != "quest_pipeline_v1":
            errors.append("meta.generator must be 'quest_pipeline_v1'")
        generated_at = meta.get("generated_at")
        if not isinstance(generated_at, str) or not generated_at.strip():
            errors.append("meta.generated_at must be a non-empty string")

    if "quest_id" not in quest or not isinstance(quest.get("quest_id"), str):
        errors.append("quest_id must be a non-empty string")

    threshold_error = _validate_optional_threshold(
        quest.get("pass_threshold"), "quest"
    )
    if threshold_error:
        errors.append(threshold_error)

    locales = quest.get("locales")
    if not isinstance(locales, dict) or not locales:
        errors.append("locales must be a non-empty mapping of locale codes to locale data")
        return errors

    # Validate each locale's episodes using episode-level validation
    for locale_code, locale_data in locales.items():
        if not isinstance(locale_data, dict):
            errors.append(f"locale '{locale_code}' must be an object")
            continue

        episodes = locale_data.get("episodes")
        if not isinstance(episodes, list) or not episodes:
            errors.append(f"locale '{locale_code}' must include a non-empty episodes list")
            continue

        seen_episode_ids = set()
        for episode in episodes:
            if not isinstance(episode, dict):
                errors.append(f"Each episode in locale '{locale_code}' must be an object")
                continue

            missing_episode_keys = REQUIRED_EPISODE_KEYS - set(episode.keys())
            if missing_episode_keys:
                errors.append(
                    f"Episode missing required keys in locale '{locale_code}': {sorted(missing_episode_keys)}"
                )

            episode_id = episode.get("episode_id")
            if not isinstance(episode_id, str) or not episode_id.strip():
                errors.append(f"episode_id must be a non-empty string in locale '{locale_code}'")
                episode_id = "<unknown_episode>"
            elif episode_id in seen_episode_ids:
                errors.append(f"Duplicate episode_id: {episode_id} in locale '{locale_code}'")
            else:
                seen_episode_ids.add(episode_id)

            threshold_error = _validate_optional_threshold(
                episode.get("pass_threshold"),
                f"episode '{episode_id}' (locale '{locale_code}')",
            )
            if threshold_error:
                errors.append(threshold_error)

            # story_sentences validation
            story_sentences = episode.get("story_sentences")
            if not isinstance(story_sentences, list) or not story_sentences:
                errors.append(
                    f"story_sentences must be a non-empty list in episode '{episode_id}' (locale '{locale_code}')"
                )
                continue

            story_sentence_ids = set()
            for i, sentence in enumerate(story_sentences, start=1):
                if not _has_gender_variants(sentence):
                    errors.append(
                        f"story_sentences[{i}] must include male and female variants in episode '{episode_id}' (locale '{locale_code}')"
                    )
                    continue

                sentence_id = sentence.get("id") if isinstance(sentence, dict) else None
                if not isinstance(sentence_id, str) or not sentence_id.strip():
                    errors.append(
                        f"story_sentences[{i}] must include a non-empty id in episode '{episode_id}' (locale '{locale_code}')"
                    )
                    continue

                if sentence_id in story_sentence_ids:
                    errors.append(
                        f"Duplicate sentence id '{sentence_id}' in episode '{episode_id}' (locale '{locale_code}')"
                    )
                else:
                    story_sentence_ids.add(sentence_id)

            # quiz validation
            quiz = episode.get("quiz")
            if not isinstance(quiz, dict):
                errors.append(
                    f"quiz must be an object in episode '{episode_id}' (locale '{locale_code}')"
                )
                continue

            questions = quiz.get("questions")
            if not isinstance(questions, list):
                errors.append(
                    f"quiz.questions must be a list in episode '{episode_id}' (locale '{locale_code}')"
                )
                continue
            # Empty questions list is allowed (no quiz for this locale/episode)
            if not questions:
                continue

            for q_index, question in enumerate(questions, start=1):
                if not isinstance(question, dict):
                    errors.append(
                        f"Question {q_index} must be an object in episode '{episode_id}' (locale '{locale_code}')"
                    )
                    continue
                errors.extend(_validate_question_shape(question, episode_id, q_index))

                if question.get("type") == "cloze":
                    sentence_id = question.get("sentence_id")
                    if isinstance(sentence_id, str) and sentence_id.strip():
                        if sentence_id not in story_sentence_ids:
                            errors.append(
                                f"cloze sentence_id not found in episode '{episode_id}', question {q_index}: {sentence_id} (locale '{locale_code}')"
                            )

            # Validate vocabulary_target_ids if provided: must be a list of integers
            vocab_ids = episode.get("vocabulary_target_ids")
            if vocab_ids is not None:
                if not isinstance(vocab_ids, list) or not all(
                    isinstance(v, int) for v in vocab_ids
                ):
                    errors.append(
                        f"vocabulary_target_ids must be a list of integers in episode '{episode_id}' (locale '{locale_code}')"
                    )

    return errors


def validate_quest_file(file_path):
    """
    Validate a quest JSON file against the expected schema.
    Args:
        file_path: path to the quest JSON file
    Returns:
        list of error messages (empty if no errors)
    """
    path = Path(file_path)
    with path.open("r", encoding="utf-8") as file_obj:
        quest = json.load(file_obj)
    return validate_quest_content(quest)


# ============================================================================
# Runtime Helpers: Token Replacement, Gender Resolution, and Access Control
# ============================================================================


def resolve_gender_variant(text_obj, gender="male"):
    """
    Resolve a gendered text object to a single string.

    Args:
        text_obj: dict with ``male`` and/or ``female`` keys, or a plain string
        gender: preferred gender (``male`` or ``female``)

    Returns:
        str: resolved text, or empty string if no variant is available

    Fallback order: requested gender -> the other variant.
    """
    if isinstance(text_obj, str):
        return text_obj

    if not isinstance(text_obj, dict):
        return ""

    preferred = "female" if gender == "female" else "male"
    other = "male" if preferred == "female" else "female"

    for key in (preferred, other):
        if isinstance(text_obj.get(key), str):
            return text_obj[key]

    return ""


def replace_tokens(text, **context):
    """
    Replace template tokens in text using context values.

    Args:
        text: string with tokens like {{pet_name}}
        **context: keyword arguments, e.g., pet_name="Fluffy"

    Returns:
        str: text with tokens replaced, escaped for HTML safety

    Supported tokens:
        {{pet_name}}: pet name from context
    """
    if not text or not isinstance(text, str):
        return text

    # Simple replacement; values are escaped before insertion
    result = text
    for key, value in context.items():
        if value is not None:
            # Escape HTML special characters in user-provided values
            escaped_value = (
                str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            )
            result = result.replace(f"{{{{{key}}}}}", escaped_value)

    return result


def apply_personalization(obj, gender="male", **context):
    """
    Recursively apply gender resolution and token replacement to a quest object.

    Processes string values and dicts with gender variants.

    Args:
        obj: string, dict, list, or other value
        gender: preferred gender for variant resolution
        **context: template context for token replacement

    Returns:
        Personalized version of obj
    """
    if isinstance(obj, dict):
        # Check if this dict is a gender variant object (has gender keys)
        if any(k in obj for k in ("male", "female")) and all(
            isinstance(v, str) or v is None for v in obj.values()
        ):
            resolved = resolve_gender_variant(obj, gender)
            return replace_tokens(resolved, **context)

        # Otherwise, recurse into dict values
        return {k: apply_personalization(v, gender, **context) for k, v in obj.items()}

    elif isinstance(obj, list):
        return [apply_personalization(item, gender, **context) for item in obj]

    elif isinstance(obj, str):
        return replace_tokens(obj, **context)

    else:
        return obj


def load_and_personalize_quest(
    quest_id, locale="en", gender="male", pet_name=None, root_dir="quests"
):
    """
    Load a quest and apply gender resolution and token replacement.

    Args:
        quest_id: quest identifier
        locale: language code (en, he, etc.)
        gender: preferred gender for story text
        pet_name: pet name for token replacement
        root_dir: quest directory root

    Returns:
        dict: personalized quest content

    Raises:
        FileNotFoundError: if quest file not found
        ValueError: if quest content is invalid
    """
    quest_obj = load_quest_content(quest_id, locale=locale, root_dir=root_dir)
    quest = get_locale_view(quest_obj, locale)

    context = {}
    if pet_name:
        context["pet_name"] = pet_name

    return apply_personalization(quest, gender, **context)


def load_episode_from_quest(
    quest_id, episode_id, locale="en", gender="male", pet_name=None, root_dir="quests"
):
    """
    Load a specific episode from a quest and apply personalization.

    Args:
        quest_id: quest identifier
        episode_id: episode identifier within the quest
        locale: language code (en, he, etc.)
        gender: preferred gender for story text
        pet_name: pet name for token replacement
        root_dir: quest directory root

    Returns:
        tuple: (quest_metadata, episode) where quest_metadata contains quest-level info
               and episode is the personalized episode dict with episode index

    Raises:
        FileNotFoundError: if quest file not found
        ValueError: if episode not found or quest content is invalid
    """
    quest_obj = load_quest_content(quest_id, locale=locale, root_dir=root_dir)
    quest = get_locale_view(quest_obj, locale)

    episodes = quest.get("episodes", [])
    episode_index = None
    episode = None

    for idx, ep in enumerate(episodes):
        if ep.get("episode_id") == episode_id:
            episode_index = idx
            episode = ep
            break

    if episode is None:
        raise ValueError(f"Episode '{episode_id}' not found in quest '{quest_id}'")

    context = {}
    if pet_name:
        context["pet_name"] = pet_name

    personalized_episode = apply_personalization(episode, gender, **context)

    # Preserve sentence IDs alongside resolved sentence text for stable quiz lookup.
    story_sentence_refs = []
    for sentence in episode.get("story_sentences", []):
        if not isinstance(sentence, dict):
            continue

        sentence_id = sentence.get("id")
        if not isinstance(sentence_id, str) or not sentence_id.strip():
            continue

        resolved_text = replace_tokens(resolve_gender_variant(sentence, gender), **context)
        story_sentence_refs.append({"id": sentence_id, "text": resolved_text})

    personalized_episode["story_sentence_refs"] = story_sentence_refs
    personalized_episode["story_sentences"] = [ref["text"] for ref in story_sentence_refs]

    learning_lang_id = None
    from connections import get_db_connection

    db = get_db_connection()
    locale_row = db.execute(
        "SELECT id FROM languages WHERE charcode = ? LIMIT 1", (locale,)
    ).fetchone()
    if locale_row is not None:
        learning_lang_id = int(locale_row["id"])

    vocabulary_target_ids = episode.get("vocabulary_target_ids")
    if learning_lang_id is not None:
        if vocabulary_target_ids is not None:
            # If explicit lemma IDs are provided, use them directly
            resolved_target_ids = [int(t) for t in vocabulary_target_ids]
        else:
            resolved_target_ids = _resolve_vocabulary_target_ids(
                episode.get("vocabulary_targets"), learning_lang_id
            )
    else:
        resolved_target_ids = []

    if vocabulary_target_ids is not None:
        personalized_episode["vocabulary_target_ids"] = [
            int(target_id) for target_id in vocabulary_target_ids
        ]

    personalized_episode["resolved_vocabulary_target_ids"] = resolved_target_ids

    # Add navigation info
    quest_metadata = {
        "quest_id": quest["quest_id"],
        "quest_line_id": quest.get("quest_line_id"),
        "title": quest.get("title"),
        "allowed_pet_label": quest.get("allowed_pet_label", ""),
        "locale": quest.get("locale", locale),
        "pass_threshold": quest.get("pass_threshold"),
        "total_episodes": len(episodes),
        "episode_number": episode_index + 1,  # 1-based index for display
        "episode_index": episode_index,  # 0-based index for navigation
    }

    # Add episode navigation
    personalized_episode["episode_number"] = episode_index + 1
    personalized_episode["total_episodes"] = len(episodes)
    personalized_episode["has_previous"] = episode_index > 0
    personalized_episode["has_next"] = episode_index < len(episodes) - 1

    if episode_index > 0:
        personalized_episode["previous_episode_id"] = episodes[episode_index - 1].get("episode_id")
    if episode_index < len(episodes) - 1:
        personalized_episode["next_episode_id"] = episodes[episode_index + 1].get("episode_id")

    return (quest_metadata, personalized_episode)


def can_user_access_quest(user_id, quest_id, locale="en"):
    """
    Check if a user can access a quest based on their active pet type.

    Args:
        user_id: user ID (requires active pet in session or DB)
        quest_id: quest identifier
        locale: language code for loading quest

    Returns:
        (bool, str): (can_access, reason) where reason is None if accessible,
                     else one of: "no_active_pet", "pet_type_not_allowed", "admin_bypass"

    Admin users always bypass restrictions.
    """
    # Import here to avoid circular dependency
    from helpers import get_active_pet_for_user, is_admin

    if is_admin():
        return (True, "admin_bypass")

    pet = get_active_pet_for_user(user_id)
    if not pet:
        return (False, "no_active_pet")

    quest_obj = load_quest_content(quest_id, locale=locale)
    try:
        quest = get_locale_view(quest_obj, locale)
    except Exception:
        quest = {}
    allowed_pet_type_ids = quest.get("allowed_pet_type_ids", [])

    # Empty list means all pets allowed
    if not allowed_pet_type_ids:
        return (True, None)

    # Check if user's pet type is in allowed list
    if pet.get("type_id") in allowed_pet_type_ids:
        return (True, None)
    else:
        return (False, "pet_type_not_allowed")
