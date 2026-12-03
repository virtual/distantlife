"""Security header, cookie, and upload-limit checks."""

import unittest

import tests.support  # noqa: F401  (must run before application import)
from application import app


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

    def test_report_only_content_security_policy(self):
        response = self.client.get("/login")
        policy = response.headers.get("Content-Security-Policy-Report-Only")
        self.assertIsNotNone(policy)
        self.assertIn("default-src 'self'", policy)
        self.assertIn("object-src 'none'", policy)
        # The enforced header stays off until the templates stop using inline
        # handlers and the external font/icon kits.
        self.assertNotIn("Content-Security-Policy", response.headers)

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
