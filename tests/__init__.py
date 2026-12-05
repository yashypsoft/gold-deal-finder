"""Test package setup: isolate tests from the real database and background jobs.

Run with:  python -m pytest   or   python -m unittest discover -s tests -t .
"""
import os
import tempfile

os.environ.setdefault("GOLD_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="gold-test-"), "test.db"))
os.environ.setdefault("DISABLE_BACKGROUND_REFRESH", "1")
os.environ.setdefault("ADMIN_TOKEN", "test-admin-token")
