from __future__ import annotations

import unittest

from questgen.validate import ValidationIssue, ValidationReport


class ValidationReportTestCase(unittest.TestCase):
    def test_empty_report_is_ok(self):
        report = ValidationReport()

        self.assertTrue(report.ok)
        self.assertEqual([], report.errors)
        self.assertEqual([], report.warnings)

    def test_errors_make_report_not_ok(self):
        report = ValidationReport()
        report.add(ValidationIssue("missing_target", "target is missing"))
        report.add(ValidationIssue("style", "consider shorter text", severity="warning"))

        self.assertFalse(report.ok)
        self.assertEqual(1, len(report.errors))
        self.assertEqual(1, len(report.warnings))
        self.assertEqual("missing_target", report.errors[0].code)

    def test_to_dict_shape(self):
        report = ValidationReport()
        report.add(ValidationIssue("empty", "text is empty", path="sentences[0]"))

        payload = report.to_dict()

        self.assertFalse(payload["ok"])
        self.assertEqual("empty", payload["issues"][0]["code"])
        self.assertEqual("sentences[0]", payload["issues"][0]["path"])


if __name__ == "__main__":
    unittest.main()
