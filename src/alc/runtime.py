"""Process plumbing shared by the poller, worker and scheduler."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
from dataclasses import dataclass

from alc.logging import get_logger
from alc.ports import StatusStore

log = get_logger(__name__)

HEARTBEAT_SECONDS = 10


def instance_name() -> str:
    """Pod name in Kubernetes (HOSTNAME), host name elsewhere."""
    return os.environ.get("HOSTNAME") or socket.gethostname()


def stop_event() -> asyncio.Event:
    """An event set on SIGTERM/SIGINT, for graceful shutdown."""
    event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, event.set)
    return event


@dataclass
class Health:
    """What this instance's heartbeat reports; the main loop changes it."""

    state: str = "online"
    detail: str = "Heartbeat"

    def set(self, state: str, detail: str) -> None:
        self.state, self.detail = state, detail


WAITING_FOR_QUEUE = "Waiting for the queue"
# A worker's last two status details: from SIGTERM until it has handed back its work,
# and after a clean exit (the Architecture page then drops its tile at once).
STOPPING = "Stopping"
STOPPED = "Stopped"


async def run_heartbeat(
    status: StatusStore,
    component: str,
    instance: str,
    stop: asyncio.Event,
    interval: float = HEARTBEAT_SECONDS,
    health: Health | None = None,
) -> None:
    health = health or Health()
    while not stop.is_set():
        try:
            await status.report(component, instance, health.state, health.detail)
        except Exception as exc:
            log.warning("heartbeat_failed", component=component, error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
