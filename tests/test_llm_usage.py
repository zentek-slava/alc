"""Language-model usage, cost estimates and the daily budget (issue #12)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx2
import pytest
from openai import AsyncOpenAI

from alc.adapters.llm import OpenAIClassifier
from alc.llm_prices import DEFAULT_PRICES, Price, estimate_cost, load_prices, price_for
from alc.llm_usage import (
    DEFAULT_LIMIT_USD,
    DEFAULT_TOKEN_CAP,
    LIMIT_KEY,
    TOKEN_CAP_KEY,
    BudgetExceeded,
    LlmMeter,
    Purpose,
    Spend,
    attributed,
    berlin_day_start,
    usage_numbers,
    validate_limit,
    validate_token_cap,
)
from tests.test_llm_adapter import completion

NOON = datetime(2026, 12, 2, 11, 0, tzinfo=UTC)  # 12:00 in Berlin


class FakeUsage:
    """Mirrors SqlUsageStore.record / spend_since."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.clock = lambda: NOON
        self.fail = False

    async def record(self, **values) -> None:
        if self.fail:
            raise RuntimeError("database down")
        self.rows.append({"at": self.clock(), **values})

    async def spend_since(self, since: datetime) -> Spend:
        if self.fail:
            raise RuntimeError("database down")
        rows = [r for r in self.rows if r["at"] >= since]
        return Spend(
            cost_usd=sum((r["estimated_cost_usd"] or Decimal(0) for r in rows), Decimal(0)),
            tokens=sum(r["input_tokens"] + r["output_tokens"] for r in rows),
            calls=len(rows),
            unpriced_calls=sum(1 for r in rows if r["estimated_cost_usd"] is None),
        )


class FakeSettings:
    def __init__(self, **values) -> None:
        self.values = dict(values)
        self.reads = 0

    async def get_many(self, keys):
        self.reads += 1
        return {k: self.values[k] for k in keys if k in self.values}


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.mono = 0.0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        step = timedelta(**delta)
        self.now += step
        self.mono += step.total_seconds()


def meter(usage=None, settings=None, clock=None, cache_seconds=10.0, prices=None):
    clock = clock or Clock(NOON)
    usage = usage or FakeUsage()
    usage.clock = clock
    return (
        LlmMeter(
            usage=usage,
            settings=settings or FakeSettings(),
            prices=prices or DEFAULT_PRICES,
            clock=clock,
            monotonic=lambda: clock.mono,
            cache_seconds=cache_seconds,
        ),
        usage,
        clock,
    )


# --- prices ------------------------------------------------------------------------------


def test_default_prices_name_their_source_and_date():
    for price in DEFAULT_PRICES.values():
        assert price.source.startswith("https://") and price.as_of


def test_cost_estimate_uses_cached_and_output_prices():
    price = DEFAULT_PRICES["gpt-5.4"]
    # 10,000 input of which 4,000 cached, 1,000 output
    cost = estimate_cost(price, 10_000, 4_000, 1_000)
    expected = (6_000 * Decimal("2.50") + 4_000 * Decimal("0.25") + 1_000 * Decimal(15)) / (
        1_000_000
    )
    assert cost == expected.quantize(Decimal("0.000001"))


def test_long_prompts_cost_more_for_the_whole_call():
    price = DEFAULT_PRICES["gpt-5.4"]
    cost = estimate_cost(price, 300_000, 0, 1_000)
    assert cost == Decimal("1.522500")  # 300k x 5.00 + 1k x 22.50, per million


def test_unknown_model_has_no_price_and_listed_snapshots_use_their_base_price():
    assert estimate_cost(price_for(DEFAULT_PRICES, "other-model"), 100, 0, 100) is None
    assert price_for(DEFAULT_PRICES, "gpt-5.4-2026-03-05") is DEFAULT_PRICES["gpt-5.4"]


@pytest.mark.parametrize(
    "sibling",
    ["gpt-5.4-pro", "gpt-5.4o", "gpt-5.4-mini", "gpt-5.4-2027-01-01", "GPT-5.4",
     "text-embedding-3-small-x", "gpt-5"],
)  # fmt: skip
def test_a_sibling_model_is_unpriced_not_priced_as_its_base(sibling):
    assert price_for(DEFAULT_PRICES, sibling) is None


def test_aliases_can_be_added_by_json():
    prices = load_prices(json.dumps({"gpt-5.4": {"aliases": ["gpt-5.4-2027-01-01"]}}))
    assert price_for(prices, "gpt-5.4-2027-01-01") is prices["gpt-5.4"]
    assert price_for(prices, "gpt-5.4-2026-03-05") is prices["gpt-5.4"]  # kept


def test_prices_can_be_overridden_or_extended_by_json():
    prices = load_prices(
        json.dumps(
            {
                "gpt-5.4": {"input": 3, "as_of": "2027-01-01"},
                "new-model": {"input": 1, "output": 2, "source": "https://example.test"},
                "no-input": {"output": 1},
            }
        )
    )
    assert prices["gpt-5.4"].input == Decimal(3) and prices["gpt-5.4"].as_of == "2027-01-01"
    assert prices["gpt-5.4"].output == Decimal("15.00")
    assert prices["new-model"] == Price(Decimal(1), None, Decimal(2), "https://example.test")
    assert "no-input" not in prices


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        '{"gpt-5.4": {"input": -1}}',
        "[1, 2]",
        '{"gpt-5.4": {"input": "NaN"}}',
        '{"gpt-5.4": {"output": "Infinity"}}',
        '{"x": {"input": 1e999}}',
        '{"gpt-5.4": {"input": "abc"}}',
        '{"gpt-5.4": {"input": true}}',
        '{"gpt-5.4": {"input": [1]}}',
        '{"gpt-5.4": 3}',
        '{"gpt-5.4": {"aliases": "gpt-5.4-x"}}',
        '{"gpt-5.4": {"input": "1e9"}}',
    ],
)
def test_an_invalid_price_override_is_ignored_with_a_warning(bad):
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        assert load_prices(bad) == DEFAULT_PRICES
    assert [e["event"] for e in logs] == ["llm_prices_override_ignored"]
    assert logs[0]["log_level"] == "warning"
    assert "NaN" not in str(logs) and "abc" not in str(logs)  # no values logged


async def test_recording_never_fails_because_of_a_bad_price():
    m, usage, _ = meter(prices={"x": Price(input=Decimal("Infinity"))})
    await m.record(Purpose.CLASSIFICATION, "x", input_tokens=10, output_tokens=1)
    (row,) = usage.rows
    assert row["estimated_cost_usd"] is None  # counted as unpriced: the token cap applies
    m, usage, _ = meter(prices={"x": Price(input=Decimal("NaN"))})
    await m.record(Purpose.CLASSIFICATION, "x", input_tokens=10)
    assert usage.rows[0]["estimated_cost_usd"] is None


def test_usage_numbers_read_chat_and_embedding_usage():
    chat = {"prompt_tokens": 120, "completion_tokens": 30}
    chat["prompt_tokens_details"] = {"cached_tokens": 64}
    assert usage_numbers(chat) == (120, 64, 30)
    assert usage_numbers({"prompt_tokens": 9, "total_tokens": 9}) == (9, 0, 0)
    assert usage_numbers(None) == (0, 0, 0)


# --- limits ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"), [("5", "5.00"), ("$0.01", "0.01"), ("12,5", "12.50"), (" 1000 ", "1000.00")]
)
def test_valid_limits(text, value):
    assert validate_limit(text) == Decimal(value)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("2.345", "2.35"),  # half up, not to even
        ("2.335", "2.34"),
        ("0.014", "0.01"),
        ("0.015", "0.02"),
        ("999.995", "1000.00"),
        ("4.999", "5.00"),
    ],
)
def test_limits_are_rounded_half_up_to_cents(text, value):
    assert str(validate_limit(text)) == value


@pytest.mark.parametrize(
    "text",
    ["0", "-1", "1000.01", "1000.001", "0.009", "0.005", "0.00", "abc", "", "NaN", "Infinity"],
)
def test_invalid_limits(text):
    with pytest.raises(ValueError):
        validate_limit(text)


def test_token_cap_bounds():
    assert validate_token_cap("2,000,000") == 2_000_000
    for bad in ("999", "100000001", "x"):
        with pytest.raises(ValueError):
            validate_token_cap(bad)


@pytest.mark.parametrize(
    ("now", "days_back", "start"),
    [
        # across the end of summer time (25 Oct 2026): local midnight, 23:00 then 22:00 UTC
        (datetime(2026, 10, 27, 12, 0, tzinfo=UTC), 6, datetime(2026, 10, 20, 22, 0, tzinfo=UTC)),
        (datetime(2026, 10, 27, 12, 0, tzinfo=UTC), 1, datetime(2026, 10, 25, 23, 0, tzinfo=UTC)),
        (datetime(2026, 10, 27, 12, 0, tzinfo=UTC), 2, datetime(2026, 10, 24, 22, 0, tzinfo=UTC)),
        # across the start of summer time (29 Mar 2026)
        (datetime(2026, 4, 1, 12, 0, tzinfo=UTC), 6, datetime(2026, 3, 25, 23, 0, tzinfo=UTC)),
    ],
)
def test_windows_count_berlin_calendar_days(now, days_back, start):
    assert berlin_day_start(now, days_back) == start


def test_the_day_starts_at_midnight_in_berlin():
    assert berlin_day_start(NOON) == datetime(2026, 12, 1, 23, 0, tzinfo=UTC)
    summer = datetime(2026, 7, 1, 21, 30, tzinfo=UTC)  # 23:30 in Berlin
    assert berlin_day_start(summer) == datetime(2026, 6, 30, 22, 0, tzinfo=UTC)


# --- the guard ---------------------------------------------------------------------------


async def test_defaults_apply_without_stored_settings():
    m, _, _ = meter()
    budget = await m.budget()
    assert budget.limit_usd == DEFAULT_LIMIT_USD == Decimal("5.00")
    assert budget.token_cap == DEFAULT_TOKEN_CAP == 2_000_000


async def test_records_attributed_rows_with_estimated_cost():
    m, usage, _ = meter()
    conversation, mail, step = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with attributed(conversation_id=conversation), attributed(inbound_mail_id=mail):
        with attributed(agent_step_key=step):
            await m.record(Purpose.EXTRACTION, "gpt-5.4", input_tokens=1000, output_tokens=100)
    await m.record(Purpose.CLASSIFICATION, "gpt-5.4", input_tokens=500, output_tokens=50)
    first, second = usage.rows
    assert (first["conversation_id"], first["inbound_mail_id"], first["agent_step_key"]) == (
        conversation,
        mail,
        step,
    )
    assert first["estimated_cost_usd"] == Decimal("0.004000")
    assert second["conversation_id"] is None and second["purpose"] == "classification"
    # no prompt or answer text is ever part of a row
    assert set(first) == {
        "at", "purpose", "model", "input_tokens", "cached_input_tokens", "output_tokens",
        "estimated_cost_usd", "conversation_id", "inbound_mail_id", "agent_step_key", "outcome",
    }  # fmt: skip


async def test_recording_never_fails_the_call():
    m, usage, _ = meter()
    usage.fail = True
    await m.record(Purpose.CLASSIFICATION, "gpt-5.4", input_tokens=1)


async def test_guard_pauses_at_the_limit_and_resumes_the_next_berlin_day():
    settings = FakeSettings(**{LIMIT_KEY: "0.01"})
    m, _, clock = meter(settings=settings)
    await m.guard(Purpose.CLASSIFICATION)
    await m.record(Purpose.CLASSIFICATION, "gpt-5.4", input_tokens=4_000)  # $0.01
    with pytest.raises(BudgetExceeded):
        await m.guard(Purpose.EXTRACTION)
    clock.advance(hours=10)  # 22:00 Berlin, same day
    with pytest.raises(BudgetExceeded):
        await m.guard(Purpose.EXTRACTION)
    clock.advance(hours=2, seconds=1)  # past midnight in Berlin
    await m.guard(Purpose.EXTRACTION)


async def test_raising_the_limit_resumes_within_the_cache_time():
    settings = FakeSettings(**{LIMIT_KEY: "0.01"})
    m, _, clock = meter(settings=settings)
    await m.record(Purpose.CLASSIFICATION, "gpt-5.4", input_tokens=4_000)
    with pytest.raises(BudgetExceeded):
        await m.guard(Purpose.CLASSIFICATION)
    settings.values[LIMIT_KEY] = "5.00"
    clock.advance(seconds=5)  # still cached
    with pytest.raises(BudgetExceeded):
        await m.guard(Purpose.CLASSIFICATION)
    clock.advance(seconds=6)
    await m.guard(Purpose.CLASSIFICATION)
    assert settings.reads == 2


async def test_the_token_cap_also_bounds_unpriced_models():
    settings = FakeSettings(**{TOKEN_CAP_KEY: 1_000})
    m, _, _ = meter(settings=settings)
    await m.record(Purpose.EXTRACTION, "unpriced-model", input_tokens=900, output_tokens=100)
    state = await m.state()
    assert state.today.cost_usd == 0 and state.today.unpriced_calls == 1
    with pytest.raises(BudgetExceeded):
        await m.guard(Purpose.EXTRACTION)


async def test_warning_from_80_percent():
    m, _, _ = meter(settings=FakeSettings(**{LIMIT_KEY: "1.00"}))
    await m.record(Purpose.EXTRACTION, "gpt-5.4", input_tokens=200_000)  # $0.50
    await m.record(Purpose.EXTRACTION, "gpt-5.4", input_tokens=116_000)  # $0.29
    assert not (await m.state()).warning
    await m.record(Purpose.EXTRACTION, "gpt-5.4", input_tokens=4_000)  # +$0.01
    state = await m.state()
    assert state.warning and not state.reached


@pytest.mark.parametrize(
    ("limit", "cap"), [("-3", "x"), ("0.00", "0"), ("0", "999"), ("1e9", "1e9"), ("", "")]
)
async def test_an_unreadable_stored_limit_fails_closed(limit, cap):
    """Review 10c: never back to the (higher) default."""
    from alc.llm_usage import SAFE_LIMIT_USD, SAFE_TOKEN_CAP

    m, _, _ = meter(settings=FakeSettings(**{LIMIT_KEY: limit, TOKEN_CAP_KEY: cap}))
    budget = await m.budget()
    assert budget.limit_usd == SAFE_LIMIT_USD == Decimal("0.50")
    assert budget.token_cap == SAFE_TOKEN_CAP
    assert SAFE_LIMIT_USD < DEFAULT_LIMIT_USD and SAFE_TOKEN_CAP < DEFAULT_TOKEN_CAP


async def test_the_guard_fails_open_when_the_database_is_down():
    m, usage, _ = meter()
    usage.fail = True
    await m.guard(Purpose.CLASSIFICATION)


# --- the adapters ------------------------------------------------------------------------


def classifier_with(m, handler):
    calls: list = []

    def recording(request):
        calls.append(request)
        return handler(request)

    client = AsyncOpenAI(
        api_key="sk-test-not-real",
        base_url="https://llm.example.test/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(recording)),
        max_retries=0,
    )
    return OpenAIClassifier(client=client, model="gpt-5.4", meter=m), calls


ANSWER = {"category": "New Order Request", "confidence": 0.9, "reason": "A pickup."}


async def test_a_classification_is_recorded_with_the_reported_tokens():
    m, usage, _ = meter()

    def answer(_):
        body = completion(ANSWER)
        body["usage"] = {"prompt_tokens": 812, "completion_tokens": 40, "total_tokens": 852}
        return httpx2.Response(200, json=body)

    classifier, _ = classifier_with(m, answer)
    mail = uuid.uuid4()
    with attributed(inbound_mail_id=mail):
        await classifier.classify("Abholung", "Bitte abholen")
    (row,) = usage.rows
    assert row["purpose"] == "classification" and row["outcome"] == "ok"
    assert (row["input_tokens"], row["output_tokens"]) == (812, 40)
    assert row["inbound_mail_id"] == mail
    assert row["estimated_cost_usd"] == Decimal("0.002630")


async def test_no_request_is_sent_when_the_budget_is_reached():
    m, _, _ = meter(settings=FakeSettings(**{LIMIT_KEY: "0.01"}))
    await m.record(Purpose.CLASSIFICATION, "gpt-5.4", input_tokens=4_000)
    classifier, calls = classifier_with(m, lambda _: httpx2.Response(200, json=completion(ANSWER)))
    with pytest.raises(BudgetExceeded):
        await classifier.classify("Abholung", "Bitte abholen")
    assert calls == []


async def test_a_failed_call_is_recorded_as_an_error():
    m, usage, _ = meter()
    classifier, _ = classifier_with(m, lambda _: httpx2.Response(500, json={"error": {}}))
    with pytest.raises(Exception):  # noqa: B017 - the adapter's own error type
        await classifier.classify("Abholung", "Bitte abholen")
    (row,) = usage.rows
    assert row["outcome"] == "error" and row["estimated_cost_usd"] == Decimal("0.000000")


async def test_a_cancelled_call_leaves_an_error_row_and_is_still_cancelled():
    import asyncio

    from alc.adapters.llm import metered

    m, usage, _ = meter()
    started = asyncio.Event()

    async def slow():
        started.set()
        await asyncio.sleep(60)

    task = asyncio.create_task(metered(m, Purpose.EXTRACTION, "gpt-5.4", slow))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (row,) = usage.rows
    assert row["outcome"] == "error" and row["purpose"] == "extraction"
    assert row["input_tokens"] == row["output_tokens"] == 0


async def test_a_timed_out_call_leaves_an_error_row_and_times_out():
    import asyncio

    from alc.adapters.llm import metered

    m, usage, _ = meter()

    async def slow():
        await asyncio.sleep(60)

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            await metered(m, Purpose.EMBEDDING, "text-embedding-3-small", slow)
    (row,) = usage.rows
    assert row["outcome"] == "error"


# --- review 10a: every chat call is bounded -------------------------------------------------


def test_completion_caps_have_defaults_and_valid_overrides_only():
    from alc.llm_usage import MAX_COMPLETION_TOKENS, completion_caps

    assert completion_caps() == MAX_COMPLETION_TOKENS
    # embeddings have no output; a Benchmark replay is capped like the step it replays
    assert set(MAX_COMPLETION_TOKENS) == set(Purpose) - {Purpose.EMBEDDING, Purpose.BENCHMARK}
    caps = completion_caps(
        '{"extraction": 6000, "classification": 10, "reply_interpretation": true,'
        ' "nonsense": 5, "resolution_tiebreak": "900"}'
    )
    assert caps[Purpose.EXTRACTION] == 6000
    assert caps[Purpose.CLASSIFICATION] == MAX_COMPLETION_TOKENS[Purpose.CLASSIFICATION]
    assert caps[Purpose.REPLY_INTERPRETATION] == MAX_COMPLETION_TOKENS[Purpose.REPLY_INTERPRETATION]
    assert caps[Purpose.RESOLUTION_TIEBREAK] == MAX_COMPLETION_TOKENS[Purpose.RESOLUTION_TIEBREAK]
    for broken in ("{", "[1]", "null"):
        assert completion_caps(broken) == MAX_COMPLETION_TOKENS  # never fails start-up


async def test_every_chat_call_carries_its_output_cap():
    import json

    import httpx2
    from openai import AsyncOpenAI

    from alc.adapters.llm import OpenAIAgentModel, OpenAIClassifier
    from alc.llm_usage import completion_caps
    from tests.fakes import BASE_TIME

    sent: list[dict] = []
    answers = {
        "classify": {"category": "New Order Request", "confidence": 0.9, "reason": "r"},
        "extract": {
            **{k: None for k in ("company", "street", "postcode", "city", "site_name")},
            **{k: None for k in ("action", "container", "waste_type", "quantity", "notes")},
            "order_numbers": [],
            "requested_date_text": None,
            "requested_date": None,
        },
        "choose": {"choice": 0},
        "reply": {"intent": "unclear"},
    }

    def handler(request):
        body = json.loads(request.content)
        sent.append(body)
        schema = json.dumps(body["response_format"])
        key = next(
            k
            for k, marker in (
                ("classify", "category"),
                ("extract", "order_numbers"),
                ("reply", "intent"),
                ("choose", ""),
            )
            if marker in schema
        )
        content = json.dumps(answers[key])
        return httpx2.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-5.4",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content, "refusal": None},
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    client = AsyncOpenAI(
        api_key="sk-test-not-real",
        base_url="https://llm.example.test/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )
    caps = completion_caps('{"extraction": 3000}')
    classifier = OpenAIClassifier(client=client, model="gpt-5.4", caps=caps)
    model = OpenAIAgentModel(client=client, model="gpt-5.4", caps=caps)
    await classifier.classify("s", "b")
    await model.extract("s", "b", BASE_TIME)
    await model.classify_reply("s", "b")
    assert [b["max_completion_tokens"] for b in sent] == [
        caps[Purpose.CLASSIFICATION],
        3000,
        caps[Purpose.REPLY_INTERPRETATION],
    ]
