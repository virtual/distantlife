"""Rate-limit behavior and coverage checks."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

import tests.support  # noqa: F401  (must run before application import)
from application import limiter, parse_rate_limit_list

ROOT = Path(__file__).resolve().parents[1]

# Flask-Limiter cannot be re-initialized after the app has served a request, so
# the behavioral check runs in a fresh process with RATELIMIT_ENABLED=1.
_RATE_LIMIT_SCRIPT = """
import tests.support  # noqa: F401
from application import app

app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = False
client = app.test_client()
credentials = {"username": "rate_limit_probe", "password": "wrong"}
for _ in range(8):
    assert client.post("/login", data=credentials).status_code != 429
assert client.post("/login", data=credentials).status_code == 429
"""

_GLOBAL_RATE_LIMIT_SCRIPT = """
import tests.support  # noqa: F401
from application import app

app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = False
client = app.test_client()
for _ in range(120):
    assert client.get("/about").status_code != 429
assert client.get("/about").status_code == 429
"""

_ENV_GLOBAL_RATE_LIMIT_SCRIPT = """
import tests.support  # noqa: F401
from application import app

app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = False
client = app.test_client()
for _ in range(5):
    assert client.get("/about").status_code != 429
assert client.get("/about").status_code == 429
"""


class RateLimitTestCase(unittest.TestCase):
    def test_default_limit_env_parser(self):
        self.assertEqual(
            ["120 per minute", "2000 per hour"],
            parse_rate_limit_list("120 per minute, 2000 per hour"),
        )
        self.assertEqual([], parse_rate_limit_list(""))
        self.assertEqual([], parse_rate_limit_list(" , "))

    def test_login_is_rate_limited(self):
        env = os.environ.copy()
        env["DISTANTLIFE_TEST_RATELIMIT"] = "1"
        result = subprocess.run(
            [sys.executable, "-c", _RATE_LIMIT_SCRIPT],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_global_default_limit_is_enforced(self):
        env = os.environ.copy()
        env["DISTANTLIFE_TEST_RATELIMIT"] = "1"
        result = subprocess.run(
            [sys.executable, "-c", _GLOBAL_RATE_LIMIT_SCRIPT],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_global_default_limit_is_env_configurable(self):
        env = os.environ.copy()
        env["DISTANTLIFE_TEST_RATELIMIT"] = "1"
        env["RATELIMIT_DEFAULT_LIMITS"] = "5 per minute"
        result = subprocess.run(
            [sys.executable, "-c", _ENV_GLOBAL_RATE_LIMIT_SCRIPT],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_global_default_limit_is_configured(self):
        limits = {str(limit.limit) for limit in limiter.limit_manager.default_limits}
        self.assertIn("120 per 1 minute", limits)
        self.assertIn("2000 per 1 hour", limits)

    def test_expensive_routes_have_limits(self):
        decorated = {key.rsplit(".", 1)[-1] for key in limiter.limit_manager._decorated_limits}
        expected = {
            "quiz_episode_submit",
            "quizset",
            "createset",
            "admin_upload",
            "uploadFiles",
            "adopt",
            "activate",
        }
        self.assertTrue(expected.issubset(decorated), expected - decorated)

    def test_upload_limit_is_restrictive(self):
        providers = []
        for key, limits in limiter.limit_manager._decorated_limits.items():
            if key.rsplit(".", 1)[-1] == "uploadFiles":
                providers.extend(limit.limit_provider for limit in limits)
        self.assertIn("10 per minute", providers)
