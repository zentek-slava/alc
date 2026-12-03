"""Configuration refusals stay on the Architecture page (checklist B9, F7).

Status rows expire a day after their last update, so a refusal must be reported again
while the refusing component runs; once reported it shows degraded, never "online" or
"No call yet".
"""

import asyncio
from datetime import UTC, datetime, timedelta

from alc.adapters.sendgrid import SendGridMailSender
from alc.adapters.zentek_connect import ZentekConnectReader
from alc.status.derive import StatusInputs, StatusRowLike, derive
from alc.status.refusals import report_configuration, run_configuration_reports
from alc.timers import Timers
from tests.fakes import FakeStatusStore
from tests.test_timers import World

NOW = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)


def refusing_sender(status) -> SendGridMailSender:
    return SendGridMailSender(
        api_key="SG.test-not-real",
        mail_from="alc@example.test",
        allowlist="",
        reply_to="",
        status=status,
    )


def http_zentek() -> ZentekConnectReader:
    return ZentekConnectReader(
        base_url="http://zc.example.test", username="u", password="p-not-real"
    )


async def test_every_configuration_refusal_is_reported_degraded():
    status = FakeStatusStore()
    await report_configuration(
        status,
        openai_reason="URL must use https",
        sender=refusing_sender(status),
        zentek=http_zentek(),
    )
    by_component = {r["component"]: r for r in status.reports}
    assert by_component["openai"]["state"] == "degraded"
    assert by_component["openai"]["detail"] == "Not configured (URL must use https)"
    assert by_component["sendgrid"]["state"] == "degraded"
    assert by_component["sendgrid"]["detail"] == "Reply refused (Allowlist empty)"
    assert by_component["zentek_connect"]["state"] == "degraded"
    assert by_component["zentek_connect"]["instance"] == "lookup"
    assert by_component["zentek_connect"]["detail"] == "Not configured (URL must use https)"


async def test_plain_not_configured_and_a_working_configuration_report_nothing():
    status = FakeStatusStore()
    unconfigured = ZentekConnectReader(base_url="", username="", password="")
    await report_configuration(status, openai_reason="not configured", zentek=unconfigured)
    await report_configuration(status, openai_reason=None, zentek=None)
    assert status.reports == []


async def test_one_failing_report_does_not_stop_the_others():
    class Flaky(FakeStatusStore):
        async def report(self, component, *args, **kwargs):
            if component == "openai":
                raise RuntimeError("database gone")
            await super().report(component, *args, **kwargs)

    status = Flaky()
    await report_configuration(status, openai_reason="URL must use https", zentek=http_zentek())
    assert [r["component"] for r in status.reports] == ["zentek_connect"]


async def test_refusals_are_reported_again_until_stopped():
    stop = asyncio.Event()
    calls = 0

    async def report():
        nonlocal calls
        calls += 1
        if calls == 3:
            stop.set()

    await asyncio.wait_for(run_configuration_reports(stop, report, every=0.01), timeout=2)
    assert calls == 3


async def test_the_scheduler_reports_a_refusing_sendgrid_on_every_timer_pass():
    """The scheduler sends reminders through SendGrid: its refusal is re-reported there
    too, beside the Salesforce switch, so it never expires while the scheduler runs."""
    w = World()
    status = FakeStatusStore()
    timers = Timers(
        store=w.store, sender=refusing_sender(status), cases=w.cases, policy=w.timers._policy
    )
    await timers.run_once()
    await timers.run_once()
    reports = [r for r in status.reports if r["component"] == "sendgrid"]
    assert len(reports) == 2
    assert reports[-1]["detail"] == "Reply refused (Allowlist empty)"


def _inputs(rows) -> StatusInputs:
    return StatusInputs(
        now=NOW,
        rows=rows,
        db_ok=True,
        queue=None,
        replicas=None,
        outbound_counts={},
    )


def _row(component, instance, state, detail, age):
    return StatusRowLike(component, instance, state, detail, None, NOW - age)


def test_a_refusal_row_shows_degraded_with_its_reason_however_old():
    rows = [
        _row(
            "zentek_connect",
            "lookup",
            "degraded",
            "Not configured (URL must use https)",
            timedelta(hours=23),
        ),
        _row(
            "sendgrid",
            "singleton",
            "degraded",
            "Reply refused (Allowlist empty)",
            timedelta(hours=23),
        ),
        _row(
            "openai",
            "singleton",
            "degraded",
            "Not configured (URL must use https)",
            timedelta(hours=23),
        ),
    ]
    views = {v.key: v for v in derive(_inputs(rows))}
    for key in ("zentek_connect", "sendgrid", "openai"):
        assert views[key].state == "degraded", key
    assert "Not configured (URL must use https)" in views["zentek_connect"].notes
    assert views["sendgrid"].label == "Reply refused"
    assert views["openai"].label == "Not configured"


async def test_a_failing_status_store_never_breaks_the_call_that_reports_a_refusal():
    from alc.status.refusals import report_refusal

    class BrokenStatus:
        async def report(self, *args, **kwargs):
            raise ConnectionError("database down")

    # The refusal is informational: the Zentek Connect lookup that reports it goes on.
    await report_refusal(BrokenStatus(), "zentek_connect", "lookup", "URL must use https")
