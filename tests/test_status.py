from dataclasses import replace
from datetime import UTC, datetime, timedelta

from alc.db.repositories import StatusRow
from alc.queue import QueueDepth
from alc.status.derive import Replicas, StatusInputs, derive

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def row(component, age_s=1, state="online", detail="Heartbeat", instance="pod-a"):
    at = NOW - timedelta(seconds=age_s)
    return StatusRow(component, instance, state, detail, at, at)


EMPTY_QUEUE = QueueDepth(0, 0)


def inputs(rows=(), queue=EMPTY_QUEUE, replicas=None, db_ok=True, unclassifiable=None):
    return StatusInputs(
        now=NOW if db_ok else None,
        rows=list(rows),
        db_ok=db_ok,
        queue=queue,
        replicas=replicas,
        poll_interval_seconds=60,
        unclassifiable=unclassifiable,
    )


def by_key(views):
    return {v.key: v for v in views}


def test_all_components_are_listed_with_valid_states():
    views = derive(inputs())
    assert [v.name for v in views] == [
        "Web",
        "Poller",
        "Worker",
        "Scheduler",
        "PostgreSQL",
        "NATS JetStream",
        "Microsoft Graph",
        "OpenAI",
        "Snowflake",
        "SendGrid",
        "Salesforce",
        "MyNature",
        "Zentek Connect",
        "Kubernetes API",
    ]
    assert {v.state for v in views} <= {"online", "degraded", "offline", "unknown"}
    assert all(v.description for v in views)


def test_fresh_heartbeat_is_online():
    v = by_key(derive(inputs([row("poller", age_s=5)])))["poller"]
    assert v.state == "online"


def test_stale_heartbeat_is_offline():
    v = by_key(derive(inputs([row("poller", age_s=31)])))["poller"]
    assert v.state == "offline"
    assert "No heartbeat" in v.label


def test_missing_heartbeat_is_offline():
    assert by_key(derive(inputs()))["scheduler"].state == "offline"


def test_replica_counts_are_attached_and_partial_readiness_is_degraded():
    replicas = {"worker": Replicas(ready=1, desired=2), "poller": Replicas(ready=1, desired=1)}
    views = by_key(derive(inputs([row("worker"), row("poller")], replicas=replicas)))
    assert views["poller"].replicas == Replicas(1, 1)
    assert views["poller"].state == "online"
    assert views["worker"].state == "degraded"


def test_each_fresh_heartbeat_is_one_instance():
    rows = [
        row("worker", instance="alc-worker-7d-bbbbb"),
        row("worker", instance="alc-worker-7d-aaaaa"),
    ]
    v = by_key(derive(inputs(rows, replicas={"worker": Replicas(2, 2)})))["worker"]
    assert v.state == "online"
    assert v.label == "2 instances running"
    assert [i.name for i in v.instances] == ["alc-worker-7d-aaaaa", "alc-worker-7d-bbbbb"]
    assert {i.state for i in v.instances} == {"online"}


def test_replicas_without_heartbeat_are_starting_instances_beside_running_ones():
    rows = [row("worker", instance="alc-worker-7d-aaaaa")]
    v = by_key(derive(inputs(rows, replicas={"worker": Replicas(1, 3)})))["worker"]
    assert v.state == "degraded"
    assert [(i.state, i.label) for i in v.instances][1:] == [("unknown", "Starting")] * 2


def test_default_floor_of_two_workers_without_heartbeat_is_offline_not_scaled_to_zero():
    v = by_key(derive(inputs([], replicas={"worker": Replicas(0, 2)})))["worker"]
    assert v.state == "offline"
    assert v.label != "Scaled to zero"
    assert [i.state for i in v.instances] == ["offline", "offline"]


def test_stale_heartbeats_are_not_instances():
    v = by_key(derive(inputs([row("worker", age_s=120)], replicas={"worker": Replicas(0, 0)})))[
        "worker"
    ]
    assert v.instances == ()


def test_worker_scaled_to_zero_with_empty_queue_is_online():
    v = by_key(derive(inputs([], queue=QueueDepth(0, 0), replicas={"worker": Replicas(0, 0)})))[
        "worker"
    ]
    assert v.state == "online"
    assert v.label == "Scaled to zero"


def test_worker_scaled_to_zero_with_waiting_mail_is_degraded():
    v = by_key(derive(inputs([], queue=QueueDepth(3, 0), replicas={"worker": Replicas(0, 0)})))[
        "worker"
    ]
    assert v.state == "degraded"


def test_worker_scaled_to_zero_with_unknown_queue_is_unknown():
    v = by_key(derive(inputs([], queue=None, replicas={"worker": Replicas(0, 0)})))["worker"]
    assert v.state == "unknown"
    assert v.label == "Scaled to zero"


def test_replicas_unknown_outside_cluster():
    views = by_key(derive(inputs([row("web")])))
    assert views["web"].replicas is None
    assert views["kubernetes"].state == "unknown"


def test_kubernetes_api_online_when_replicas_were_read():
    v = by_key(derive(inputs(replicas={"web": Replicas(2, 2)})))["kubernetes"]
    assert v.state == "online"


def test_queue_depth_shown_on_nats():
    v = by_key(derive(inputs(queue=QueueDepth(4, 1))))["nats"]
    assert v.state == "online"
    assert v.queue_depth == 5


def test_nats_unreachable_is_offline():
    v = by_key(derive(inputs(queue=None)))["nats"]
    assert v.state == "offline"
    assert v.queue_depth is None


def test_database_unreachable_makes_heartbeats_unknown():
    views = by_key(derive(inputs(db_ok=False)))
    assert views["postgres"].state == "offline"
    assert views["poller"].state == "unknown"
    assert views["graph"].state == "unknown"


def test_graph_and_openai_follow_last_call_result():
    views = by_key(
        derive(
            inputs(
                [
                    row(
                        "graph",
                        state="offline",
                        detail="Token request failed (HTTP 401)",
                        instance="-",
                    ),
                    row("openai", state="offline", detail="not configured", instance="-"),
                ]
            )
        )
    )
    assert views["graph"].state == "offline"
    # a short headline plus a human second line instead of a raw code
    assert views["graph"].label == "Token request failed"
    assert views["graph"].notes == ("Not authorised (HTTP 401)",)
    assert views["openai"].state == "offline"
    assert views["openai"].label == "not configured"
    assert views["openai"].notes == ()


def test_graph_without_any_call_is_unknown():
    assert by_key(derive(inputs()))["graph"].state == "unknown"


def test_stale_graph_result_is_unknown():
    v = by_key(derive(inputs([row("graph", age_s=600, instance="-")])))["graph"]
    assert v.state == "unknown"


def test_salesforce_waits_for_the_scheduler_to_report_its_switch():
    views = by_key(derive(inputs()))
    assert views["salesforce"].state == "unknown"
    assert views["salesforce"].label == "Switch state not reported yet"


def _switch(on, cases=None, calls=()):
    detail = "Switch on" if on else "Switch off"
    rows = [row("salesforce", instance="switch", detail=detail), *calls]
    return replace(inputs(rows), salesforce_cases=cases)


def test_salesforce_switched_off_counts_recorded_cases():
    v = by_key(derive(_switch(False, {"stubbed": 2, "real": 0})))["salesforce"]
    assert (v.state, v.label, v.switch_on) == (
        "online",
        "Switch off — 2 Cases recorded, none sent",
        False,
    )
    one = by_key(derive(_switch(False, {"stubbed": 1, "real": 0})))["salesforce"]
    assert one.label == "Switch off — 1 Case recorded, none sent"


def test_salesforce_switched_on_counts_created_cases_and_shows_failures():
    v = by_key(derive(_switch(True, {"stubbed": 1, "real": 3})))["salesforce"]
    assert (v.state, v.label, v.switch_on) == ("online", "3 Cases created", True)
    assert v.notes == ("1 Case recorded while the switch was off",)
    failed = row(
        "salesforce",
        instance="-",
        state="offline",
        detail="Last Case failed (HTTP 401)",
    )
    v = by_key(derive(_switch(True, {"stubbed": 0, "real": 0}, [failed])))["salesforce"]
    assert v.state == "offline" and v.label == "0 Cases created"
    assert v.notes == ("Last Case failed", "Not authorised (HTTP 401)")


def test_salesforce_cases_that_need_a_person_degrade_the_tile_with_a_fixed_reason():
    counts = {"stubbed": 1, "real": 2, "failed": 1, "unconfirmed": 2, "retrying": 0}
    off = by_key(derive(_switch(False, counts)))["salesforce"]
    assert off.state == "degraded"
    assert off.notes[0] == "Cases to check by hand: 1 failed, 2 unconfirmed"
    on = by_key(derive(_switch(True, counts)))["salesforce"]
    assert on.state == "degraded" and on.label == "2 Cases created"
    assert "Cases to check by hand: 1 failed, 2 unconfirmed" in on.notes
    retrying = {"stubbed": 0, "real": 0, "failed": 0, "unconfirmed": 0, "retrying": 1}
    v = by_key(derive(_switch(True, retrying)))["salesforce"]
    assert v.state == "online" and v.notes == ("1 Case to be tried again",)


def test_snowflake_shows_the_location_directory():
    refreshed = NOW - timedelta(minutes=12)
    rows = [row("snowflake", instance="directory", detail="Last refresh succeeded")]
    inp = replace(inputs(rows), directory_entries=1234, directory_refreshed_at=refreshed)
    v = by_key(derive(inp))["snowflake"]
    assert v.state == "online"
    assert v.label == "Location directory: 1234 entries, refreshed 12 min ago"
    assert v.notes == ()


def test_snowflake_failure_is_shown_with_its_reason():
    rows = [
        row(
            "snowflake",
            instance="directory",
            state="offline",
            detail="Last refresh failed (HTTP 401)",
        ),
    ]
    inp = replace(inputs(rows), directory_entries=0)
    v = by_key(derive(inp))["snowflake"]
    assert v.state == "offline"
    assert v.label == "Location directory: 0 entries, not refreshed yet"
    assert v.notes == ("Last refresh failed", "Not authorised (HTTP 401)")


def test_sendgrid_shows_its_last_reply():
    rows = [row("sendgrid", state="degraded", detail="Reply refused (Allowlist empty)")]
    v = by_key(derive(inputs(rows)))["sendgrid"]
    assert v.state == "degraded" and v.label == "Reply refused"
    assert v.notes == ("Allowlist empty",)
    assert by_key(derive(inputs()))["sendgrid"].label == "No call yet"


def test_stubbed_targets_count_recorded_requests():
    inp = replace(inputs(), outbound_counts={"mynature": 3, "zentek_connect": 1})
    views = by_key(derive(inp))
    assert views["mynature"].label == "3 requests recorded, none sent"
    assert views["zentek_connect"].label == "1 request recorded, none sent"
    assert views["mynature"].state == "online"
    failed = [
        row(
            "zentek_connect", instance="lookup", state="degraded", detail="Lookup failed (HTTP 503)"
        )
    ]
    v = by_key(derive(replace(inputs(failed), outbound_counts={})))["zentek_connect"]
    assert v.state == "degraded" and v.label == "0 requests recorded, none sent"
    assert v.notes == ("Lookup failed", "Service error (HTTP 503)")


def test_error_class_names_become_short_human_phrases():
    from alc.status.derive import split_detail

    assert split_detail("Last call failed (APIConnectionError)") == (
        "Last call failed",
        "Could not connect",
    )
    assert split_detail("Last call failed (RateLimitError)") == (
        "Last call failed",
        "Rate limit reached",
    )
    assert split_detail("Graph list request failed (HTTP 503)") == (
        "Graph list request failed",
        "Service error (HTTP 503)",
    )
    assert split_detail("Graph unreachable (ConnectTimeout)") == ("Graph unreachable", "Timed out")
    assert split_detail("Last call failed (SomeBrandNewError)") == (
        "Last call failed",
        "Some brand new error",
    )
    assert split_detail("Last read returned 3 mail(s)") == ("Last read returned 3 mail(s)", "")


def test_mails_that_used_up_their_attempts_are_counted_on_openai_without_flipping_it():
    ok = row("openai", detail="Last call succeeded", instance="-")
    one = by_key(derive(inputs([ok], unclassifiable=1)))["openai"]
    assert one.state == "online"
    assert one.notes == ("1 mail could not be categorised",)
    many = by_key(derive(inputs([ok], unclassifiable=3)))["openai"]
    assert many.notes == ("3 mails could not be categorised",)
    assert by_key(derive(inputs([ok], unclassifiable=0)))["openai"].notes == ()


def test_a_service_waiting_for_the_queue_is_degraded():
    rows = [row("worker", state="degraded", detail="Waiting for the queue", instance="w-a")]
    v = by_key(derive(inputs(rows, replicas={"worker": Replicas(1, 1)})))["worker"]
    assert v.state == "degraded"
    assert v.label == "Waiting for the queue"
    assert [(i.state, i.label) for i in v.instances] == [("degraded", "Waiting for the queue")]


def test_replica_tiles_are_capped_at_the_desired_count_keeping_the_newest():
    """A replaced pod's last heartbeat is still fresh for a while; it gets no third tile."""
    rows = [
        row("worker", age_s=25, instance="alc-worker-old"),
        row("worker", age_s=2, instance="alc-worker-new1"),
        row("worker", age_s=3, instance="alc-worker-new2"),
    ]
    v = by_key(derive(inputs(rows, replicas={"worker": Replicas(2, 2)})))["worker"]
    assert [i.name for i in v.instances] == ["alc-worker-new1", "alc-worker-new2"]
    assert v.label == "2 instances running"


def test_replica_tiles_are_not_capped_when_the_desired_count_is_unknown():
    rows = [row("worker", instance=f"w-{n}") for n in range(3)]
    assert len(by_key(derive(inputs(rows)))["worker"].instances) == 3


def test_a_url_without_https_reads_as_not_configured():
    from alc.status.derive import split_detail

    assert split_detail("Last refresh failed (URL must use https)") == (
        "Last refresh failed",
        "Not configured (URL must use https)",
    )


def _budget(spent: str, limit: str = "5.00", tokens: int = 0):
    from decimal import Decimal

    from alc.llm_usage import Budget, BudgetState, Spend

    return BudgetState(Budget(Decimal(limit)), Spend(Decimal(spent), tokens, 1))


def test_openai_shows_todays_spend_against_the_daily_limit():
    inp = replace(inputs([row("openai", detail="Last call OK")]), llm_budget=_budget("1.234"))
    v = by_key(derive(inp))["openai"]
    assert v.state == "online"
    assert "Today ≈ $1.23 of $5.00" in v.notes


def test_openai_warns_from_80_percent_of_the_daily_limit():
    inp = replace(inputs([row("openai", detail="Last call OK")]), llm_budget=_budget("4.10"))
    v = by_key(derive(inp))["openai"]
    assert v.state == "online"
    assert "82 % of today's language-model budget used" in v.notes


def test_a_reached_budget_degrades_openai_with_a_plain_reason():
    inp = replace(inputs([row("openai", detail="Last call OK")]), llm_budget=_budget("5.01"))
    v = by_key(derive(inp))["openai"]
    assert v.state == "degraded"
    assert v.label == "Daily budget reached — paused until tomorrow or until the limit is raised"
    assert "Today ≈ $5.01 of $5.00" in v.notes


def test_a_reached_token_cap_also_pauses():
    inp = replace(
        inputs([row("openai", detail="Last call OK")]), llm_budget=_budget("0.10", tokens=2_000_000)
    )
    v = by_key(derive(inp))["openai"]
    assert v.state == "degraded" and v.label.startswith("Daily budget reached")
    assert "Today ≈ $0.10 of $5.00 · 2,000,000 of 2,000,000 tokens" in v.notes
