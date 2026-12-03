"""Configuration refusals on the Architecture page (checklist B9).

A remote system that ALC will not call because of how it is configured (a URL without
https, an empty SendGrid allowlist) is shown degraded with the reason. Plain "not
configured" (no credentials at all, as in local development) is not a refusal.

Status rows are deleted a day after their last update (alc.scheduler.STATUS_RETENTION),
and with no row a tile falls back to "online" or "No call yet". A refusal reported once
at start would therefore vanish while every call is still skipped. So the components
that hold the configuration report it again every REPORT_EVERY while they run: the
worker in its own loop (OpenAI, SendGrid, Zentek Connect), the scheduler on every timer
pass (SendGrid, and the Salesforce switch with a refused URL or missing credentials
while it is on). Each skipped call reports it too. We chose
re-reporting over exempting such rows from the expiry: the row then always describes
the configuration of a running component, and once the configuration is fixed the old
refusal is overwritten by the next call or expires a day later, instead of staying
forever.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from alc.logging import get_logger
from alc.status import components as c

log = get_logger(__name__)

NOT_CONFIGURED = "not configured"
# Well inside STATUS_RETENTION (one day).
REPORT_EVERY = 3600.0  # seconds


def is_refusal(reason: str | None) -> bool:
    return bool(reason) and reason != NOT_CONFIGURED


def refusal_detail(reason: str) -> str:
    return f"Not configured ({reason})"


async def report_refusal(status, component: str, instance: str, reason: str) -> None:
    """Degraded with the reason, and a log event (identifiers and fixed reasons only)."""
    log.warning("configuration_refused", component=component, reason=reason)
    try:
        await status.report(component, instance, "degraded", refusal_detail(reason), ok=False)
    except Exception as exc:  # the status row is informational: never breaks the caller
        log.warning("refusal_report_failed", component=component, error=type(exc).__name__)


async def report_configuration(
    status, *, openai_reason: str | None = None, sender=None, zentek=None
) -> None:
    """Report every configuration refusal the worker knows of. Each report is
    informational: one failing does not stop the others."""
    steps: list[Callable[[], Awaitable[None]]] = []
    if is_refusal(openai_reason):
        steps.append(lambda: report_refusal(status, c.OPENAI, c.SINGLETON, openai_reason))
    if sender is not None:
        steps.append(sender.report_readiness)  # "Reply refused (…)" while it would refuse
    zentek_reason = getattr(zentek, "not_configured_reason", None)
    if is_refusal(zentek_reason):
        steps.append(lambda: report_refusal(status, c.ZENTEK_CONNECT, "lookup", zentek_reason))
    for step in steps:
        try:
            await step()
        except Exception as exc:  # the status row is informational only
            log.warning("readiness_report_failed", error=type(exc).__name__)


async def run_configuration_reports(
    stop: asyncio.Event, report: Callable[[], Awaitable[None]], every: float = REPORT_EVERY
) -> None:
    """`report()` now and then every `every` seconds until `stop` is set."""
    while not stop.is_set():
        await report()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=every)
