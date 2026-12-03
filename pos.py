"""Part-of-speech normalization helpers.

POS values live in the ``word_type`` table and are referenced by both
``lemma.pos_id`` and ``sense.part_of_speech``.  Imports and admin forms accept
common aliases (``adjective``, ``adverb``, ...) but store one canonical short
label per part of speech so the two columns cannot drift apart.
"""

from __future__ import annotations

from typing import Any, Optional

# Canonical short labels, matching the vocabulary starter CSV and admin UI.
POS_ALIASES = {
    "noun": "noun",
    "n": "noun",
    "verb": "verb",
    "v": "verb",
    "adjective": "adj",
    "adj": "adj",
    "adverb": "adv",
    "adv": "adv",
    "preposition": "prep",
    "prep": "prep",
    "pronoun": "pron",
    "pron": "pron",
    "conjunction": "conj",
    "conj": "conj",
    "determiner": "det",
    "det": "det",
    "interjection": "interj",
    "interj": "interj",
    "numeral": "num",
    "num": "num",
    "particle": "part",
    "part": "part",
    "phrase": "phrase",
    "other": "other",
}


def normalize_pos(value: Any) -> str:
    """Return the canonical POS label for *value*.

    Known aliases map to a short canonical label.  Unknown values are kept in
    lower case instead of being discarded, so an import can still record a part
    of speech the database has not seen before.
    """
    text = str(value or "").strip().lower()
    if not text:
        return ""
    return POS_ALIASES.get(text, text)


def parse_pos_id(value: Any) -> Optional[int]:
    """Parse an admin form or query value into a positive integer ID."""
    try:
        pos_id = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return pos_id if pos_id > 0 else None


def pos_id_exists(db, pos_id: int) -> bool:
    """Return True when *pos_id* references a row in ``word_type``."""
    row = db.execute(
        "SELECT 1 FROM word_type WHERE id = ? LIMIT 1",
        (int(pos_id),),
    ).fetchone()
    return row is not None


def resolve_pos_id(db, value: Any, *, create: bool = True) -> Optional[int]:
    """Return the ``word_type`` ID for a POS label.

    Labels are normalized first, so ``adjective`` and ``adj`` resolve to the
    same row.  When *create* is true an unknown label is inserted using its
    normalized form.
    """
    label = normalize_pos(value)
    if not label:
        return None

    row = db.execute(
        "SELECT id FROM word_type WHERE lower(type) = lower(?) LIMIT 1",
        (label,),
    ).fetchone()
    if row is not None:
        return int(row["id"])

    if not create:
        return None

    inserted = db.execute("INSERT INTO word_type (type) VALUES (?)", (label,))
    return int(inserted.lastrowid)
