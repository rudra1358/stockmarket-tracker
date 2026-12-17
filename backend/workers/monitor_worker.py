"""
Standalone monitoring worker.

Use this when you want the monitor in its own process/service (e.g. a systemd
unit) instead of inside the web server:

    RUN_MONITOR_IN_PROCESS=false   (in .env, so the web server doesn't also start one)
    python -m backend.workers.monitor_worker

Even if both run by mistake, the database lease makes sure only one of them
evaluates alerts at a time.
"""
from __future__ import annotations

import logging
import signal
import threading

from ..app import setup_logging
from ..database import init_db
from ..services.stock_monitor import monitor


def main() -> None:
    setup_logging()
    init_db()
    stop = threading.Event()

    def _handle(sig, _frame):
        logging.getLogger("worker").info("signal %s - stopping", sig)
        stop.set()

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)
    monitor.start()
    stop.wait()
    monitor.stop()


if __name__ == "__main__":
    main()
