"""Hebrew text helpers shared by translation and summary validation."""

from __future__ import annotations

import re

NIQQUD = re.compile(r"[\u0591-\u05C7]")
LATIN = re.compile(r"[A-Za-z]")
PARENTHETICAL = re.compile(r"[()\[\]{}]")
HEBREW_WORD = re.compile(r"[\u0590-\u05FF]+")
HEBREW_LETTER = re.compile(r"[\u05D0-\u05EA]")
PUNCTUATION = re.compile(r"[\u05BE\u05C0\u05C3\u05C6\u05F3\u05F4,.;:!?\"'`\-–—]")
FINAL_FORMS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})


def strip_niqqud(text: str) -> str:
    return NIQQUD.sub("", text)


def normalize_hebrew(text: str) -> str:
    return strip_niqqud(text).translate(FINAL_FORMS)


def has_latin_letters(text: str) -> bool:
    return bool(LATIN.search(text))


def has_parenthetical(text: str) -> bool:
    return bool(PARENTHETICAL.search(text))


def has_hebrew_letters(text: str) -> bool:
    return bool(HEBREW_LETTER.search(text))


def hebrew_tokens(text: str) -> list[str]:
    cleaned = PUNCTUATION.sub(" ", normalize_hebrew(text))
    return HEBREW_WORD.findall(cleaned)


def contains_hebrew_target(text: str, form: str) -> bool:
    """Approximate Hebrew form matching.

    Accepts the exact form, common prefix particles (``לגן`` for ``גן``), and
    simple suffixes (``גנים`` for ``גן``).  Matching ignores niqqud.
    """
    tokens = hebrew_tokens(text)
    form_tokens = hebrew_tokens(form)
    if not form_tokens:
        return True
    if len(form_tokens) > 1:
        phrase = " ".join(form_tokens)
        return phrase in " ".join(tokens)

    target = form_tokens[0]
    for token in tokens:
        if token == target:
            return True
        if len(target) >= 2 and (token.endswith(target) or token.startswith(target)):
            return True
    return False


__all__ = [
    "contains_hebrew_target",
    "has_hebrew_letters",
    "has_latin_letters",
    "has_parenthetical",
    "hebrew_tokens",
    "normalize_hebrew",
    "strip_niqqud",
]
