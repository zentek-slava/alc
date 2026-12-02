"""SIGTERM ends poller, worker and scheduler promptly, even while the queue is unreachable.

Runs the real entry points as subprocesses against closed ports (no Docker needed).
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys

import pytest

UNREACHABLE = {
    "DATABASE_URL": "postgresql+asyncpg://alc:alc@127.0.0.1:1/alc",
    "NATS_URL": "nats://127.0.0.1:1",
    "HOSTNAME": "shutdown-test",
}


async def _start(module: str, tmp_path, extra=None):
    env = {
        **os.environ,
        **UNREACHABLE,
        "LIVENESS_FILE": str(tmp_path / "alive"),
        **(extra or {}),
    }
    for key in ("GRAPH_MAILBOX", "OPENAI_API_KEY"):
        env.pop(key, None)
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        module,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )


async def _wait_for_event(proc, event: str) -> list[dict]:
    seen: list[dict] = []
    async with asyncio.timeout(20):
        while True:
            line = await proc.stdout.readline()
            if not line:
                raise AssertionError(f"process ended before {event!r}: {seen}")
            try:
                record = json.loads(line)
            except ValueError:
                continue
            seen.append(record)
            if record.get("event") == event:
                return seen


@pytest.mark.parametrize("module", ["alc.worker", "alc.poller"])
async def test_sigterm_ends_the_wait_for_an_unreachable_queue(module, tmp_path):
    proc = await _start(module, tmp_path)
    try:
        await _wait_for_event(proc, "queue_connect_failed")
        assert (tmp_path / "alive").exists()  # the waiting loop keeps the liveness file fresh
        proc.send_signal(signal.SIGTERM)
        async with asyncio.timeout(10):
            code = await proc.wait()
        assert code == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_sigterm_ends_the_scheduler(tmp_path):
    proc = await _start("alc.scheduler", tmp_path)
    try:
        await _wait_for_event(proc, "retention_failed")  # database unreachable
        proc.send_signal(signal.SIGTERM)
        async with asyncio.timeout(10):
            code = await proc.wait()
        assert code == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def test_liveness_probe_reports_a_stale_file(tmp_path, monkeypatch):
    from alc import liveness

    path = tmp_path / "alive"
    monkeypatch.setenv("LIVENESS_FILE", str(path))
    assert liveness.main(["60"]) == 1  # missing
    liveness.touch(path)
    assert liveness.main(["60"]) == 0
    old = path.stat().st_mtime - 120
    os.utime(path, (old, old))
    assert liveness.main(["60"]) == 1
