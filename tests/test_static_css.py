import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLESHEET = ROOT / "static" / "styles.css"


class StaticStylesheetTestCase(unittest.TestCase):
    def test_progress_width_classes_use_valid_percentage_values(self):
        css = STYLESHEET.read_text(encoding="utf-8")

        self.assertNotRegex(
            css,
            re.compile(r"width:\s*\d+\s+%"),
            "percentage widths must not contain a space before %",
        )

        for percent in (0, 1, 50, 100):
            self.assertIn(
                f".progress-width-{percent} {{\n  width: {percent}%;\n}}",
                css,
            )


if __name__ == "__main__":
    unittest.main()
