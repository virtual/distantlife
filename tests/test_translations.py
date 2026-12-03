"""Translation catalog completeness checks.

The UI uses semantic message keys (``ui.train``), so a missing key degrades to
the raw key at runtime instead of an English string. These checks fail the
build when a key used in a template or root module is absent from either
catalog, when an entry is fuzzy or empty, or when the compiled ``.mo`` is stale.
"""

import re
import unittest
from gettext import GNUTranslations
from pathlib import Path

from babel.messages.pofile import read_po

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ("en", "he")

# Matches gettext calls in templates and root Python modules, matching babel.cfg.
_KEY_PATTERN = re.compile(r"""_\(\s*['"]([^'"]+)['"]""")


def _catalog_path(locale):
    return ROOT / "translations" / locale / "LC_MESSAGES" / "messages.po"


def _compiled_path(locale):
    return ROOT / "translations" / locale / "LC_MESSAGES" / "messages.mo"


def _read_catalog(locale):
    with _catalog_path(locale).open("rb") as file_obj:
        return read_po(file_obj)


def _used_keys():
    keys = set()
    sources = [path for path in ROOT.glob("*.py") if path.is_file()]
    sources += list((ROOT / "templates").rglob("*.html"))
    for path in sources:
        keys.update(_KEY_PATTERN.findall(path.read_text(encoding="utf-8")))
    return keys


class TranslationCatalogTestCase(unittest.TestCase):
    def test_every_used_key_has_an_entry(self):
        used = _used_keys()
        self.assertTrue(used)
        for locale in LOCALES:
            catalog = _read_catalog(locale)
            available = {message.id for message in catalog if message.id}
            missing = sorted(used - available)
            self.assertEqual([], missing, f"{locale} is missing keys: {missing}")

    def test_no_fuzzy_entries(self):
        for locale in LOCALES:
            catalog = _read_catalog(locale)
            fuzzy = sorted(
                message.id for message in catalog if message.id and message.fuzzy
            )
            self.assertEqual([], fuzzy, f"{locale} has fuzzy entries: {fuzzy}")

    def test_no_empty_translations(self):
        for locale in LOCALES:
            catalog = _read_catalog(locale)
            empty = sorted(
                message.id for message in catalog if message.id and not message.string
            )
            self.assertEqual([], empty, f"{locale} has empty translations: {empty}")

    def test_compiled_catalog_is_current(self):
        for locale in LOCALES:
            catalog = _read_catalog(locale)
            expected = {
                message.id
                for message in catalog
                if message.id and not message.fuzzy
            }
            with _compiled_path(locale).open("rb") as file_obj:
                compiled = set(GNUTranslations(file_obj)._catalog) - {""}
            missing = sorted(expected - compiled)
            stale = sorted(compiled - expected)
            self.assertEqual([], missing, f"{locale} .mo is missing: {missing}")
            self.assertEqual([], stale, f"{locale} .mo has stale entries: {stale}")
