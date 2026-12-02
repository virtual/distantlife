"""Distant Life test package.

Importing the package bootstraps the isolated test database and environment
before any test module can import ``application`` or ``connections``, both of
which read environment variables at import time.
"""

import tests.support  # noqa: F401  (must run before application imports)
