import logging
import math
import os
import random
import re
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import flash, redirect, render_template, request, session
from flask_babel import gettext as _

from connections import get_db_connection
from lexicon import get_primary_form_for_sense, get_sense_translations

con = get_db_connection()
db = con

logger = logging.getLogger(__name__)


STARTER_PET_TYPE_IDS = (1, 6, 10, 26, 16)  # Dragon, Genie, Faun, Cerberus, Cyclops

XP_EXP_BASE = 16
XP_EXP_GROWTH = 1.45
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Centralized password rules used by backend and frontend
PASSWORD_RULES = {
    "min_length": 12,
    "require_uppercase": True,
    "require_lowercase": True,
    "require_number": True,
    "require_symbol": True,
}


# ============================================================================
# Exponential Leveling System
# ============================================================================
# Total XP for a level follows:
# floor(XP_EXP_BASE * (XP_EXP_GROWTH^(level - 1) - 1))
#
# This starts fast and scales up naturally:
#   Level 1: 0 exp total
#   Level 2: 7 exp total
#   Level 3: 17 exp total
#   Level 6: 86 exp total


def _level_to_total_xp(level):
    """Convert a target level to the minimum total XP threshold for that level."""
    if level <= 1:
        return 0
    return math.floor(XP_EXP_BASE * (math.pow(XP_EXP_GROWTH, level - 1) - 1))


def _total_xp_to_level(total_exp):
    """Convert total XP to level using the configured exponential curve."""
    level = 1
    while total_exp >= _level_to_total_xp(level + 1):
        level += 1
    return level


def exp_required_for_level(level):
    """
    Calculate total experience required to reach a given level.

        Uses exponential formula:
            floor(XP_EXP_BASE * (XP_EXP_GROWTH^(level - 1) - 1))

    Level 1 requires 0 exp (starting point).

    Args:
        level: Target level (1-based)

    Returns:
        int: Total experience points needed to reach that level
    """
    return int(_level_to_total_xp(level))


def get_total_xp_for_level(level):
    """Calculates total XP needed for a given level using the exponential curve."""
    return exp_required_for_level(level)


def check_level_up(current_level, current_total_xp):
    """Determines whether current total XP has reached the next level threshold."""
    next_level_xp = get_total_xp_for_level(int(current_level) + 1)
    return int(current_total_xp) >= next_level_xp


def get_level_from_exp(total_exp):
    """
    Calculate current level from total experience points.

    Args:
        total_exp: Total experience accumulated

    Returns:
        int: Current level (minimum 1)
    """
    total_exp = max(0, int(total_exp))
    level = _total_xp_to_level(total_exp)
    return max(1, level)


def get_level_progress(total_exp):
    """
    Get current level, experience towards next level, and progress percentage.

    Args:
        total_exp: Total experience accumulated

    Returns:
        dict with keys:
            - level: Current level
            - current_exp: Experience accumulated in current level
            - exp_for_next: Experience required for next level
            - progress_percent: Progress towards next level (0-100)
    """
    current_level = get_level_from_exp(total_exp)
    exp_at_current_level = exp_required_for_level(current_level)
    exp_at_next_level = exp_required_for_level(current_level + 1)

    current_exp = total_exp - exp_at_current_level
    exp_needed = exp_at_next_level - exp_at_current_level

    progress_percent = int((current_exp / exp_needed) * 100) if exp_needed > 0 else 0
    progress_percent = min(100, max(0, progress_percent))  # Clamp 0-100

    return {
        "level": current_level,
        "current_exp": current_exp,
        "exp_for_next": exp_needed,
        "progress_percent": progress_percent,
    }


def _quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def _validate_identifier(name, kind):
    if not isinstance(name, str) or not _IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"invalid {kind} name")
    return name


def table_exists(table_name):
    try:
        safe_name = _validate_identifier(table_name, "table")
    except ValueError:
        return False

    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (safe_name,),
    ).fetchone()
    return row is not None


def using_lemma_schema():
    return table_exists("lemma") and table_exists("set_item")


def canonical_vocab_enabled():
    """Return whether canonical vocabulary writes should be used."""
    value = os.getenv("VOCAB_CANONICAL_ENABLED")
    if value is None:
        return True if using_lemma_schema() else False
    return value.strip().lower() not in {"0", "false", "no", "off"}


def apology(message, code=400):
    """Render message as an apology to user."""
    return render_template("apology.html", message=message, code=code), code


def login_required(f):
    """
    Decorate routes to require login.

    https://flask.palletsprojects.com/en/1.1.x/patterns/viewdecorators/
    """

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session_get_int("user_id") is None:
            return redirect("/login")
        return f(*args, **kwargs)

    return decorated_function


def adopted_pet_required(f):
    """
    Requires user to have an adopted active pet.
    """

    @login_required
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Admins may preview unpublished content without an active pet.
        if request.args.get("preview") == "1" and is_admin():
            return f(*args, **kwargs)
        user_id = session_get_int("user_id")
        active_pet = session.get("active_pet")
        if isinstance(active_pet, dict) and active_pet.get("id"):
            return f(*args, **kwargs)

        user_row = db.execute(
            "SELECT active_pet_id FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if user_row is not None and user_row["active_pet_id"] is not None:
            refreshed_pet_id = set_active_pet_in_session(user_id)
            if refreshed_pet_id is not None:
                return f(*args, **kwargs)

            # Active pet reference is stale (e.g., deleted pet). Clear it.
            db.execute("UPDATE users SET active_pet_id = NULL WHERE id = ?", (user_id,))
            con.commit()
            session.pop("active_pet", None)

        flash(_("ui.adopt_your_first_pet"))
        return redirect("/adopt")

    return decorated_function


def admin_required(f):
    """
    Decorate routes to require admin role.
    """

    @wraps(f)
    def decorated_function(*args, **kwargs):
        roles = db.execute(
            "SELECT roles FROM users WHERE id = ?", (session_get_int("user_id"),)
        ).fetchall()
        if len(roles) != 1:
            return apology("invalid user id", 403)
        else:
            if int(roles[0]["roles"]) != 9:
                # Not Admin
                return redirect("/")
        return f(*args, **kwargs)

    return decorated_function


def usd(value):
    """Format value as USD."""
    return f"${value:,.2f}"


def set_active_pet_in_session(user_id):
    """
    Query a user for their active pet and set it in the Session

      :param int user_id - user's ID
      :returns:
      - id of active pet
    """
    pet_columns = table_columns("pets")
    gender_column = "pets.gender AS gender" if "gender" in pet_columns else "NULL AS gender"
    active_pet_info = db.execute(
        f"SELECT pets.id, pets.name, pet_types.pet_type, pets.exp, pet_types.imgsrc, {gender_column} FROM pets JOIN users ON users.active_pet_id = pets.id JOIN pet_types ON pet_types.id = pets.type WHERE users.id = ?",
        (user_id,),
    ).fetchall()
    if len(active_pet_info) == 1:
        gender = normalize_pet_gender(active_pet_info[0]["gender"])
        active_pet = {
            "name": active_pet_info[0]["name"],
            "type": active_pet_info[0]["pet_type"],
            "exp": active_pet_info[0]["exp"],
            "id": active_pet_info[0]["id"],
            "imgsrc": active_pet_info[0]["imgsrc"],
            "gender": gender,
            "gender_label": get_pet_gender_label(gender),
            "gender_icon_class": get_pet_gender_icon_class(gender),
        }
        session["active_pet"] = active_pet
        return active_pet["id"]


def normalize_pet_gender(gender):
    """Return a valid pet gender, falling back to ``male`` for legacy data."""
    if gender in ("male", "female"):
        return gender
    if gender is not None:
        logger.warning("Invalid pet gender %r; falling back to 'male'", gender)
    return "male"


def choose_pet_gender(default_gender=None):
    """Choose a gender for a new pet."""
    if default_gender in ("male", "female"):
        return default_gender
    return random.choice(["male", "female"])


def get_pet_gender_label(gender):
    """Return a translated pet gender label."""
    if normalize_pet_gender(gender) == "female":
        return _("ui.gender.female")
    return _("ui.gender.male")


def get_pet_gender_icon_class(gender):
    """Return the icon class used to render the pet gender."""
    if normalize_pet_gender(gender) == "female":
        return "fa fa-solid fa-venus"
    return "fa fa-solid fa-mars"


def get_lock_icon_class(locked=True):
    """Return the Font Awesome icon class for a locked or unlocked state."""
    if locked:
        return "fal fa-lock"
    return "fal fa-unlock"


def set_languages(user_id):
    """
    Query the preferred and targeted learning languages given a user's id and add them to the session for the language key

      :param int user_id - user's ID
    """

    language_info = db.execute(
        """
        SELECT 
            users.preferred_lang,
            users.learning_lang,
            pl.dir,
            pl.charcode,
            pl.localization,
            ll.charcode as learning_charcode,
            ll.dir as learning_dir
        FROM users 
        JOIN languages pl ON users.preferred_lang = pl.id 
        JOIN languages ll ON users.learning_lang = ll.id 
        WHERE users.id = ?
    """,
        (user_id,),
    ).fetchall()

    if len(language_info) == 1:
        language = {
            "preferred": language_info[0]["preferred_lang"],
            "learning": language_info[0]["learning_lang"],
            "dir": language_info[0]["dir"],
            "learning_dir": language_info[0]["learning_dir"],
            "charcode": language_info[0]["charcode"],
            "learning_charcode": language_info[0]["learning_charcode"],
            "localization": language_info[0]["localization"],
        }
        session["language"] = language
        return True


def get_learning_language_charcode(user_id=None):
    """
    Get the charcode for the user's target learning language.
    Uses session data if available, otherwise queries the database.

    :param user_id: User ID (optional, uses current session user if not provided)
    :return: Language charcode (e.g., 'he', 'en') or 'en' as fallback
    """
    # Try to get from session first
    if session.get("language") and session.get("language").get("learning_charcode"):
        return session.get("language").get("learning_charcode")

    # Fallback to database query if user_id provided
    if user_id:
        result = db.execute(
            """
            SELECT ll.charcode 
            FROM users 
            JOIN languages ll ON users.learning_lang = ll.id 
            WHERE users.id = ?
        """,
            (user_id,),
        ).fetchone()
        if result:
            return result["charcode"]

    return "en"  # Default fallback


def resolve_canonical_sense_id(word_ref):
    """Resolve a legacy word ID, lemma ID, or sense ID to a canonical sense ID."""
    if word_ref is None:
        return None

    try:
        ref_id = int(word_ref)
    except (TypeError, ValueError):
        return None

    if not using_lemma_schema():
        return ref_id

    sense_row = db.execute(
        "SELECT id FROM sense WHERE id = ? LIMIT 1",
        (ref_id,),
    ).fetchone()
    if sense_row is not None:
        return int(sense_row["id"])

    legacy_row = db.execute(
        """
        SELECT s.id AS sense_id
        FROM lemma l
        JOIN sense s ON s.lemma_id = l.id AND s.is_primary = 1
        WHERE l.legacy_word_id = ?
        LIMIT 1
        """,
        (ref_id,),
    ).fetchone()
    if legacy_row is not None:
        return int(legacy_row["sense_id"])

    lemma_row = db.execute(
        """
        SELECT s.id AS sense_id
        FROM sense s
        WHERE s.lemma_id = ? AND s.is_primary = 1
        LIMIT 1
        """,
        (ref_id,),
    ).fetchone()
    if lemma_row is not None:
        return int(lemma_row["sense_id"])

    return None


def get_word_translation(word_id, orig_lang="", trans_lang="", include_unpublished=False):
    """
    Given word_id, returns translated word in original (native) language

      :param int word_id - word ID in translated language
      :param int orig_lang - the language to return the given word in
      :param int trans_lang - the language the word is in
      :param bool include_unpublished - admin view: allow draft translation targets
      :returns:
          - string - word translated into orig_lang
    """

    if orig_lang == "":
        orig_lang = session.get("language")["preferred"]
    if trans_lang == "":
        trans_lang = session.get("language")["learning"]

    if using_lemma_schema():
        source_sense_id = resolve_canonical_sense_id(word_id)
        if source_sense_id is None:
            return ""

        translated_senses = get_sense_translations(
            db,
            source_sense_id,
            orig_lang,
            published_only=not include_unpublished,
        )

        if len(translated_senses) == 0:
            return ""

        form = get_primary_form_for_sense(db, int(translated_senses[0]["sense_id"]))
        return form["value"] if form is not None else ""

    translation = db.execute(
        "SELECT wordstr FROM words where id = (SELECT word_translation.trans_word FROM words JOIN word_translation ON word_translation.orig_word = words.id WHERE words.id = ? AND word_translation.trans_lang = ? AND word_translation.orig_lang = ?)",
        (
            word_id,
            orig_lang,
            trans_lang,
        ),
    ).fetchall()
    if len(translation) == 0:
        return ""
    return translation[0]["wordstr"]


def get_sets(language_id="", trans_lang="", published_only=True):
    """
    Returns all word sets for a given language

      :param int language_id - the language to return the given word in
      :param int trans_lang - the language the word is in
      :param bool published_only - learner view: hide draft set names/items
      :returns:
          - list of words
    """
    if trans_lang == "":
        trans_lang = session.get("language")["learning"]
    if language_id == "":
        language_id = session.get("language")["preferred"]

    filters = ["word_sets.language_id = ?"]
    params = [trans_lang]
    if published_only:
        # Hide sets whose name lemma is unpublished, and sets with no
        # published items.  NULL set_name_sense_id means the name is not a
        # canonical lemma (older rows), which we keep visible.
        filters.append(
            """
            (word_sets.set_name_sense_id IS NULL OR EXISTS (
                SELECT 1
                FROM sense ns
                JOIN lemma nl ON nl.id = ns.lemma_id
                WHERE ns.id = word_sets.set_name_sense_id
                  AND nl.state = 'published'
            ))
            """
        )
        filters.append(
            """
            EXISTS (
                SELECT 1
                FROM set_item si
                JOIN sense s ON s.id = si.sense_id
                JOIN lemma l ON l.id = s.lemma_id
                WHERE si.word_set_id = word_sets.id
                  AND l.state = 'published'
            )
            """
        )

    setsqry = db.execute(
        f"""
        SELECT word_sets.id AS id,
               word_sets.imgsrc AS imgsrc,
               word_sets.set_name_sense_id AS setnameid,
               lf.value AS wordstr
        FROM word_sets
        LEFT JOIN sense s ON s.id = word_sets.set_name_sense_id
        LEFT JOIN lemma_form lf ON lf.lemma_id = s.lemma_id AND lf.is_primary = 1
        WHERE {" AND ".join(filters)}
        """,
        tuple(params),
    ).fetchall()

    sets = []
    for setinfo in setsqry:
        if setinfo["setnameid"] is not None:
            translation = get_word_translation(
                int(setinfo["setnameid"]),
                language_id,
                trans_lang,
                include_unpublished=not published_only,
            )
        else:
            translation = ""

        if published_only:
            totalcount = db.execute(
                """
                SELECT COUNT(*) AS count
                FROM set_item si
                JOIN sense s ON s.id = si.sense_id
                JOIN lemma l ON l.id = s.lemma_id
                WHERE si.word_set_id = ? AND l.state = 'published'
                """,
                (setinfo["id"],),
            ).fetchall()
        else:
            totalcount = db.execute(
                "select count(*) as count from set_item where word_set_id =  ?",
                (setinfo["id"],),
            ).fetchall()

        learnedcount = 0
        if session_get_int("user_id") is not None:
            learnedcount = db.execute(
                """
                SELECT COUNT(*) AS count
                FROM words_learned wl
                JOIN sets_learned sl ON sl.id = wl.sets_learned_id
                WHERE sl.user_id = ? AND sl.wordsets = ?
                """,
                (session_get_int("user_id"), setinfo["id"]),
            ).fetchone()["count"]

        setinfo = {
            "id": setinfo["id"],
            "set_name": setinfo["wordstr"],
            "imgsrc": setinfo["imgsrc"],
            "totalcount": totalcount[0]["count"],
            "completed": int(totalcount[0]["count"]) > 0
            and int(learnedcount) >= int(totalcount[0]["count"]),
            "translation": translation,
        }
        sets.append(setinfo)
    return sets


def get_set_by_id(set_id, published_only=True):
    """
    Returns set information for a specific word set

    :param int set_id: word set ID
    :param bool published_only: learner view: hide draft set names
    :returns:
        - id - word set ID
        - wordstr - name of word set
        - setnameid - word ID of wordstr
        - imgsrc - image path for set cover image
    """
    state_filter = ""
    if published_only:
        state_filter = " AND (s.id IS NULL OR l.state = 'published')"
    setsqry = db.execute(
        f"""
        SELECT word_sets.id AS id,
               lf.value AS wordstr,
               word_sets.set_name_sense_id AS setnameid,
               word_sets.imgsrc AS imgsrc
        FROM word_sets
        LEFT JOIN sense s ON s.id = word_sets.set_name_sense_id
        LEFT JOIN lemma l ON l.id = s.lemma_id
        LEFT JOIN lemma_form lf ON lf.lemma_id = s.lemma_id AND lf.is_primary = 1
        WHERE word_sets.language_id = ? AND word_sets.id = ?{state_filter}
        """,
        (session.get("language")["learning"], set_id),
    ).fetchall()

    return setsqry[0]


def get_words_by_set_id(set_id, published_only=True):
    """
    Returns all words in a single set

      :param int set_id: word set ID
      :param bool published_only: learner view: hide draft lemmas
      :returns:
          - list of words
    """
    state_filter = " AND l.state = 'published'" if published_only else ""
    words = db.execute(
        f"""
        SELECT s.id AS id,
               lf.value AS wordstr,
               COALESCE(l.pronunciation, '') AS pronunciation,
             COALESCE(word_type.type, CAST(s.part_of_speech AS TEXT), '') AS type,
               l.audiopath AS audiosrc
        FROM set_item
        JOIN sense s ON s.id = set_item.sense_id
        JOIN lemma l ON l.id = s.lemma_id
        LEFT JOIN lemma_form lf ON lf.lemma_id = l.id AND lf.is_primary = 1
        LEFT JOIN word_type ON word_type.id = s.part_of_speech
        WHERE set_item.word_set_id = ?{state_filter}
        ORDER BY set_item.id ASC
        """,
        (set_id,),
    ).fetchall()

    words_with_translation = []
    for word in words:
        word_translation = get_word_translation(
            int(word["id"]), include_unpublished=not published_only
        )
        word_with_translation = dict(word)
        word_with_translation["translation"] = word_translation
        words_with_translation.append(word_with_translation)

    return words_with_translation


def get_role():
    """
    Returns the role of the active user

      :returns:
          - integer - role ID
    """
    rolesqry = db.execute(
        "SELECT roles FROM users WHERE id =  ?", (session_get_int("user_id"),)
    ).fetchall()
    role = rolesqry[0]["roles"]
    return role


def is_admin():
    """
    Returns True if the current user is an admin (role ID 9).

      :returns:
          - boolean - True if admin, False otherwise
    """
    return get_role() == 9


def initialize_user_pet_unlocks(user_id):
    """
    Ensure a user has starter pet unlocks.

      :param int user_id - user's ID
    """
    if not table_exists("user_pet_unlocks"):
        return

    for pet_type_id in STARTER_PET_TYPE_IDS:
        db.execute(
            "INSERT OR IGNORE INTO user_pet_unlocks (user_id, pet_type_id, unlocked_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            (int(user_id), int(pet_type_id)),
        )
    con.commit()


def unlock_pet_for_user(user_id, pet_type_id):
    """
    Unlock a pet type for a user.

      :param int user_id - user's ID
      :param int pet_type_id - pet type ID
      :returns:
          - boolean - True if unlock data is available and insert attempted
    """
    if not table_exists("user_pet_unlocks"):
        return False

    db.execute(
        "INSERT OR IGNORE INTO user_pet_unlocks (user_id, pet_type_id, unlocked_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
        (int(user_id), int(pet_type_id)),
    )
    con.commit()
    return True


def can_user_adopt_pet_type(user_id, pet_type_id):
    """
    Return whether the user can adopt a given pet type.
    Admin users bypass lock checks.

      :param int user_id - user's ID
      :param int pet_type_id - pet type ID
      :returns:
          - boolean
    """
    if is_admin():
        return True

    # Fallback while migration is rolling out.
    if not table_exists("user_pet_unlocks"):
        return True

    unlocked = db.execute(
        "SELECT 1 FROM user_pet_unlocks WHERE user_id = ? AND pet_type_id = ? LIMIT 1",
        (int(user_id), int(pet_type_id)),
    ).fetchone()
    return unlocked is not None


def get_adoptable_pet_types_for_user(user_id):
    """
    Return pet types adoptable by the active user.
    Admin users see all pet types.

      :param int user_id - user's ID
      :returns:
          - list of rows
    """
    if is_admin() or not table_exists("user_pet_unlocks"):
        return db.execute("SELECT * FROM pet_types ORDER BY id").fetchall()

    return db.execute(
        """
        SELECT pt.*
        FROM pet_types pt
        INNER JOIN user_pet_unlocks upu ON pt.id = upu.pet_type_id
        WHERE upu.user_id = ?
        ORDER BY pt.id
        """,
        (int(user_id),),
    ).fetchall()


def get_active_pet_for_user(user_id):
    """
    Fetch the currently active pet for a user.

    Returns a dict with id, type_id, name, and gender when available, or None if no active pet.

      :param int user_id - user's ID
      :returns:
          - dict with keys: id, type_id, name, gender
          - None if user has no active pet
    """
    columns = table_columns("pets")
    gender_column = "p.gender AS gender" if "gender" in columns else "NULL AS gender"
    type_column = "p.type AS type_id" if "type" in columns else "p.type_id AS type_id"

    pet = db.execute(
        f"""
        SELECT p.id, {type_column}, p.name, {gender_column}
        FROM pets p
        JOIN users u ON u.active_pet_id = p.id
        WHERE u.id = ?
        LIMIT 1
        """,
        (int(user_id),),
    ).fetchone()
    if pet is None:
        return None
    result = dict(pet)
    result["gender"] = normalize_pet_gender(result.get("gender"))
    return result


def get_pet_type_info(pet_type_id):
    """Return ``{id, pet_type, imgsrc}`` for a pet type, or ``None``."""
    if pet_type_id is None:
        return None
    row = db.execute(
        "SELECT id, pet_type, imgsrc FROM pet_types WHERE id = ?",
        (int(pet_type_id),),
    ).fetchone()
    return dict(row) if row else None


def get_owned_pet_type_ids_for_user(user_id):
    """
    Return a list of pet type IDs owned by the user.

      :param int user_id - user's ID
      :returns:
          - list of integer pet type IDs
    """
    rows = db.execute(
        """
        SELECT DISTINCT p.type AS type_id
        FROM owners o
        JOIN pets p ON p.id = o.pet_id
        WHERE o.owner_id = ?
        ORDER BY p.type
        """,
        (int(user_id),),
    ).fetchall()
    return [int(row["type_id"]) for row in rows]


def session_get_int(key):
    """
    Returns the value of a stored session variable converted to integer

      :returns:
          - integer
    """
    if session.get(key) is not None:
        return int(session.get(key))
    else:
        return None


def table_columns(table_name):
    """Return column names for a table."""
    try:
        safe_name = _validate_identifier(table_name, "table")
    except ValueError:
        return []

    if not table_exists(safe_name):
        return []

    rows = db.execute(f"PRAGMA table_info({_quote_identifier(safe_name)})").fetchall()
    return [row["name"] for row in rows]


def current_timestamp():
    """Return a SQLite-friendly timestamp string."""
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def record_set_learned(user_id, set_id, subject="", word_count=0):
    """Create or refresh a learned-set record for the user."""
    columns = table_columns("sets_learned")
    existing = db.execute(
        "SELECT id FROM sets_learned WHERE user_id = ? AND wordsets = ?",
        (user_id, set_id),
    ).fetchone()

    values = {
        "subject": subject,
        "user_id": user_id,
        "wordsets": set_id,
        "started": current_timestamp(),
        "completed": current_timestamp(),
    }

    if existing is None:
        insert_columns = [
            column
            for column in ["subject", "user_id", "wordsets", "started", "completed"]
            if column in columns
        ]
        placeholders = ", ".join(["?"] * len(insert_columns))
        db.execute(
            f"INSERT INTO sets_learned ({', '.join(insert_columns)}) VALUES ({placeholders})",
            tuple(values[column] for column in insert_columns),
        )
        con.commit()
        return db.execute(
            "SELECT id FROM sets_learned WHERE user_id = ? AND wordsets = ?",
            (user_id, set_id),
        ).fetchone()["id"]

    update_columns = [column for column in ["subject", "completed"] if column in columns]
    if update_columns:
        assignments = ", ".join([f"{column} = ?" for column in update_columns])
        db.execute(
            f"UPDATE sets_learned SET {assignments} WHERE id = ?",
            tuple(values[column] for column in update_columns) + (existing["id"],),
        )
        con.commit()
    return existing["id"]


def record_words_learned(user_id, learned_id, word_ids):
    """Create learned-word rows for the given set completion."""
    columns = table_columns("words_learned")
    word_column = "sense_id" if "sense_id" in columns else "word"
    learned_column = "learned" if "learned" in columns else None
    timestamp_columns = [column for column in ["created_at", "updated_at"] if column in columns]

    for word_id in word_ids:
        existing = db.execute(
            f"SELECT id FROM words_learned WHERE user_id = ? AND {word_column} = ?",
            (user_id, word_id),
        ).fetchone()
        if existing is not None:
            continue

        insert_columns = ["user_id", word_column, "sets_learned_id"]
        values = [user_id, word_id, learned_id]
        if learned_column is not None:
            insert_columns.append(learned_column)
            values.append(True)
        for column in timestamp_columns:
            insert_columns.append(column)
            values.append(current_timestamp())

        placeholders = ", ".join(["?"] * len(insert_columns))
        db.execute(
            f"INSERT INTO words_learned ({', '.join(insert_columns)}) VALUES ({placeholders})",
            tuple(values),
        )

    con.commit()


def has_completed_episode(user_id, quest_id, episode_id):
    """Return True if the user has completed the given quest episode."""
    if not table_exists("user_completed_episodes"):
        return False

    row = db.execute(
        "SELECT 1 FROM user_completed_episodes WHERE user_id = ? AND quest_id = ? AND episode_id = ? LIMIT 1",
        (int(user_id), str(quest_id), str(episode_id)),
    ).fetchone()
    return row is not None


def record_episode_completed(user_id, quest_id, episode_id):
    """Record that a user completed a specific quest episode.

    Returns True if this is the first time the episode was recorded (inserted),
    False if it already existed or if the table is not available.
    """
    # Lazily create the table if it doesn't exist so migrations are optional.
    if not table_exists("user_completed_episodes"):
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_completed_episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                quest_id TEXT NOT NULL,
                episode_id TEXT NOT NULL,
                completed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, quest_id, episode_id)
            )
            """
        )
        con.commit()

    existing = db.execute(
        "SELECT id FROM user_completed_episodes WHERE user_id = ? AND quest_id = ? AND episode_id = ?",
        (int(user_id), str(quest_id), str(episode_id)),
    ).fetchone()
    if existing is not None:
        return False

    db.execute(
        "INSERT INTO user_completed_episodes (user_id, quest_id, episode_id, completed_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
        (int(user_id), str(quest_id), str(episode_id)),
    )
    con.commit()
    return True


def _ensure_quest_progress_table():
    """Create the per-line progress table lazily for older databases."""
    if table_exists("user_quest_progress"):
        return
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_quest_progress (
            user_id INTEGER NOT NULL,
            quest_line_id TEXT NOT NULL,
            last_completed_at TEXT,
            next_unlock_at TEXT,
            PRIMARY KEY (user_id, quest_line_id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_user_quest_progress_unlock
        ON user_quest_progress(user_id, next_unlock_at)
        """
    )
    con.commit()


def _quest_utc_now(now=None):
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, str):
        text = now.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        value = datetime.fromisoformat(text)
    else:
        value = now
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _quest_timestamp(value):
    return (
        _quest_utc_now(value)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def get_quest_progress(user_id, quest_line_id):
    """Return the stored per-line progress row, or ``None``."""
    _ensure_quest_progress_table()
    row = db.execute(
        """
        SELECT last_completed_at, next_unlock_at
        FROM user_quest_progress
        WHERE user_id = ? AND quest_line_id = ?
        """,
        (int(user_id), str(quest_line_id)),
    ).fetchone()
    return dict(row) if row else None


def get_quest_cooldown(user_id, quest_line_id, *, now=None):
    """Return the line cooldown as ``{next_unlock_at, remaining_seconds}``."""
    progress = get_quest_progress(user_id, quest_line_id)
    if not progress or not progress.get("next_unlock_at"):
        return {"next_unlock_at": None, "remaining_seconds": 0}

    next_unlock = _quest_utc_now(progress["next_unlock_at"])
    remaining = (next_unlock - _quest_utc_now(now)).total_seconds()
    remaining = max(0, int(math.ceil(remaining)))
    return {
        "next_unlock_at": progress["next_unlock_at"],
        "remaining_seconds": remaining,
    }


def record_quest_episode_completion(
    user_id,
    quest_id,
    quest_line_id,
    episode_id,
    *,
    cooldown_hours=24,
    now=None,
):
    """Record an episode completion and start the line cooldown.

    The cooldown only moves when the episode is newly completed.  Retaking an
    already-completed episode therefore never resets or extends it.

    Returns ``True`` when this was the first completion of the episode.
    """
    first_time = record_episode_completed(user_id, quest_id, episode_id)
    if not first_time:
        return False

    _ensure_quest_progress_table()
    completed_at = _quest_utc_now(now)
    unlocks_at = completed_at + timedelta(hours=float(cooldown_hours))
    db.execute(
        """
        INSERT INTO user_quest_progress
            (user_id, quest_line_id, last_completed_at, next_unlock_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, quest_line_id) DO UPDATE SET
            last_completed_at = excluded.last_completed_at,
            next_unlock_at = excluded.next_unlock_at
        """,
        (
            int(user_id),
            str(quest_line_id),
            _quest_timestamp(completed_at),
            _quest_timestamp(unlocks_at),
        ),
    )
    con.commit()
    return True


def format_quest_unlock_delay(seconds):
    """Format a cooldown as a short human-readable ``23h 59m`` label."""
    seconds = max(0, int(seconds or 0))
    if seconds <= 0:
        return ""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m"
    return f"{secs}s"


def get_learning_progress(user_id):
    """Return aggregate learning progress for a user."""
    learned_words = db.execute(
        "SELECT COUNT(*) AS count FROM words_learned WHERE user_id = ?",
        (user_id,),
    ).fetchone()["count"]
    learned_sets = db.execute(
        "SELECT COUNT(*) AS count FROM sets_learned WHERE user_id = ?",
        (user_id,),
    ).fetchone()["count"]
    recent_sets = db.execute(
        """
        SELECT subject, wordsets, completed
        FROM sets_learned
        WHERE user_id = ?
        ORDER BY completed DESC, id DESC
        LIMIT 5
        """,
        (user_id,),
    ).fetchall()
    return {
        "learned_words": learned_words,
        "learned_sets": learned_sets,
        "recent_sets": recent_sets,
    }


def update_experience(amount):
    """
    Updates the experience by the given amount

      :param int amount: experience amount to increase or decrease
      :returns:
          - int - a pet's total experience including the added amount
    """
    activepetqry = db.execute(
        "SELECT active_pet_id FROM users WHERE id =  ?", (session_get_int("user_id"),)
    ).fetchone()
    active_pet_id = int(activepetqry["active_pet_id"])
    expqry = db.execute("SELECT exp FROM pets WHERE id =  ?", (active_pet_id,)).fetchall()
    exp = int(expqry[0]["exp"]) + int(amount)

    updateqry = db.execute("UPDATE pets SET exp = ? WHERE id = ?", (exp, active_pet_id))
    con.commit()
    if updateqry.rowcount > 0:
        # Update session active pet safely if present
        active_pet = session.get("active_pet")
        if isinstance(active_pet, dict):
            active_pet["exp"] = exp
            session["active_pet"] = active_pet
        return exp
    else:
        return 0
