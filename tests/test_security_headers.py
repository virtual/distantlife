"""Security header, cookie, and upload-limit checks."""

import re
import unittest
from pathlib import Path

import tests.support  # noqa: F401  (must run before application import)
from application import app

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
INLINE_HANDLER_RE = re.compile(r"<[^>]+\son[a-z]+\s*=", re.IGNORECASE)
INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
INLINE_STYLE_RE = re.compile(r"<[^>]+\sstyle\s*=", re.IGNORECASE)


class SecurityConfigTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()

    def test_safe_headers_are_present(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(
            response.headers.get("Referrer-Policy"),
            "strict-origin-when-cross-origin",
        )
        self.assertIn("Permissions-Policy", response.headers)

    def test_content_security_policy_is_enforced(self):
        response = self.client.get("/login")
        policy = response.headers.get("Content-Security-Policy")
        self.assertIsNotNone(policy)
        self.assertNotIn("Content-Security-Policy-Report-Only", response.headers)

        directives = {
            part.strip().split(" ", 1)[0]: part.strip()
            for part in policy.split(";")
            if part.strip()
        }
        self.assertEqual("default-src 'self'", directives["default-src"])
        self.assertNotIn("'unsafe-inline'", directives["script-src"])
        self.assertIn("https://kit.fontawesome.com", directives["script-src"])
        self.assertIn("object-src 'none'", policy)

    def test_templates_have_no_inline_scripts_or_styles(self):
        offenders = []
        for path in sorted(TEMPLATES_DIR.rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            relative = path.relative_to(TEMPLATES_DIR)
            if INLINE_HANDLER_RE.search(text):
                offenders.append(f"{relative}: inline event handler")
            if INLINE_SCRIPT_RE.search(text):
                offenders.append(f"{relative}: inline script")
            if INLINE_STYLE_RE.search(text):
                offenders.append(f"{relative}: inline style")
        self.assertEqual([], offenders)

    def test_secure_transport_headers_are_off_for_http_tests(self):
        response = self.client.get("/login")
        self.assertNotIn("Strict-Transport-Security", response.headers)
        self.assertFalse(app.config["SESSION_COOKIE_SECURE"])

    def test_session_cookie_policy(self):
        self.assertTrue(app.config["SESSION_COOKIE_HTTPONLY"])
        self.assertEqual(app.config["SESSION_COOKIE_SAMESITE"], "Lax")

    def test_upload_size_limit_is_enforced(self):
        original_limit = app.config["MAX_CONTENT_LENGTH"]
        app.config["MAX_CONTENT_LENGTH"] = 64
        try:
            response = self.client.post(
                "/login",
                data={"username": "a" * 200, "password": "b" * 200},
            )
        finally:
            app.config["MAX_CONTENT_LENGTH"] = original_limit
        self.assertEqual(response.status_code, 413)
