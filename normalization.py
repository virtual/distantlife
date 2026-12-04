import re
import unicodedata

# Hebrew cantillation and nikkud marks.
HEBREW_NIKKUD_RE = re.compile(r"[\u0591-\u05C7]")
WHITESPACE_RE = re.compile(r"\s+")


def strip_nikkud(text):
    """Return Hebrew text without nikkud/cantillation marks."""
    if text is None:
        return ""
    normalized = unicodedata.normalize("NFC", str(text))
    return HEBREW_NIKKUD_RE.sub("", normalized)


def has_nikkud(text):
    """Return True if the text contains Hebrew nikkud/cantillation marks."""
    if not text:
        return False
    return HEBREW_NIKKUD_RE.search(str(text)) is not None


def split_nikkud_primary(text, vocalization=""):
    """Move nikkud from a primary form into the vocalization field.

    Returns ``(clean_primary, vocalization, moved)``.  The primary form is
    always stored without nikkud.  When no vocalization was supplied, the
    vocalized spelling becomes the vocalization; an existing vocalization is
    preserved rather than overwritten.
    """
    value = "" if text is None else str(text).strip()
    vocalization = "" if vocalization is None else str(vocalization).strip()
    if not has_nikkud(value):
        return value, vocalization, False
    if not vocalization:
        vocalization = value
    return strip_nikkud(value).strip(), vocalization, True


def normalize_lemma_form_value(text, language_code=""):
    """Normalize a lemma form value for storage.

    Hebrew values keep their shape but lose nikkud for storage/search.
    English values are lowercased so display and matching stay stable.
    """
    if text is None:
        return ""

    value = unicodedata.normalize("NFC", str(text)).strip()
    code = (language_code or "").strip().lower()
    if code in {"he", "heb", "hebrew"}:
        value = strip_nikkud(value)
    elif code in {"en", "eng", "english"}:
        value = value.lower()

    return WHITESPACE_RE.sub(" ", value)


def compute_search_key(text, language_code=""):
    """Build a normalized search key for indexed lookups."""
    if text is None:
        return ""

    value = unicodedata.normalize("NFC", str(text)).strip()
    code = (language_code or "").strip().lower()
    if code in {"he", "heb", "hebrew"}:
        value = strip_nikkud(value)

    value = WHITESPACE_RE.sub(" ", value)
    return value.lower()
