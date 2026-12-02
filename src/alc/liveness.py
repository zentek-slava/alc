"""Liveness file: the main loop of poller, worker and scheduler touches it every turn.

The Kubernetes liveness probe runs `python -m alc.liveness MAX_AGE_SECONDS`, which fails
when the file is older than that, so a hung main loop is restarted. The separate
heartbeat task does not touch it: a heartbeat alone proves only that the event loop runs.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

DEFAULT_FILE = "/tmp/alc-alive"  # noqa: S108 - an emptyDir mounted at /tmp in the pod


def liveness_path() -> Path:
    return Path(os.environ.get("LIVENESS_FILE") or DEFAULT_FILE)


def touch(path: Path | str | None = None) -> None:
    """Mark the main loop alive. Never raises: a full /tmp must not stop the service."""
    try:
        Path(path or liveness_path()).touch()
    except OSError:
        pass


def is_fresh(path: Path, max_age: float, now: float | None = None) -> bool:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return False
    return (time.time() if now is None else now) - mtime <= max_age


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    max_age = float(args[0]) if args else 300.0
    return 0 if is_fresh(liveness_path(), max_age) else 1


if __name__ == "__main__":
    sys.exit(main())
