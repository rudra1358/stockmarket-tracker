"""Test setup: isolated SQLite DB, simulated data, monitor driven manually."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="isa-test-")
os.environ.update({
    # TEST_DATABASE_URL lets the same suite run against PostgreSQL
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db",
    "MARKET_DATA_PROVIDER": "simulated",
    "RUN_MONITOR_IN_PROCESS": "false",
    "APP_PASSWORD": "",
    "TELEGRAM_BOT_TOKEN": "TEST_TOKEN",
    "CALLMEBOT_ENABLED": "true",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
