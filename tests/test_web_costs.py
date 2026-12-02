"""The Agent page's language-model cost panel and the daily limit editor (issue #12)."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from alc.llm_prices import DEFAULT_PRICES
from alc.llm_usage import LIMIT_KEY, CostService, LlmMeter
from tests.fakes import FakeAppSettings, FakeUsageStore
from tests.test_web import csrf_from, login
from tests.test_web_agent import AgentEnv

NOW = datetime.now(UTC)


class CostEnv(AgentEnv):
    def __init__(self) -> None:
        super().__init__()
        self.usage = FakeUsageStore()
        self.settings = FakeAppSettings()
        self.env.services.costs = CostService(
            usage=self.usage, settings=self.settings, prices=DEFAULT_PRICES
        )


@pytest.fixture
def a():
    return CostEnv()


@pytest.fixture
def client(a):
    with a.client() as c:
        yield c


def spend_some(a) -> uuid.UUID:
    expensive = uuid.uuid4()
    a.usage.thread_tokens[expensive] = "ALC-7Q2M9X4K1P3T"
    a.usage.add(NOW - timedelta(days=40), cost="0.500000", tokens=(100_000, 5_000))
    a.usage.add(NOW - timedelta(days=3), "extraction", "0.020000", (5_000, 500),
                conversation_id=expensive)  # fmt: skip
    a.usage.add(NOW, "reply_interpretation", "0.004000", (1_200, 80), conversation_id=uuid.uuid4())
    a.usage.add(NOW, "embedding", "0.000010", (500, 0))
    return expensive


def panel(html: str) -> str:
    match = re.search(r'<section id="llm-cost".*?</section>', html, re.S)
    assert match, "no cost panel"
    return match.group(0)


def test_the_overview_shows_spend_tokens_days_purposes_and_conversations(client, a):
    expensive = spend_some(a)
    login(client)
    html = client.get("/agent").text
    p = panel(html)
    assert "Language-model cost" in p
    # today: a meter against the $5.00 default limit, tokens next to money
    assert re.search(r"\$0\.0040.*?of \$5\.00", p, re.S)
    assert "1,780 tokens" in p
    assert 'class="meter__bar"' in p or "<progress" in p
    # 7 days, 30 days, and the total since the first recorded call
    assert "$0.0240" in p and "$0.5240" in p
    assert re.search(r"Since \d\d\.\d\d\.\d{4}", p)
    # the last 14 days as a bar list, oldest first
    assert len(re.findall(r'class="barlist__row', p)) == 14
    # cost by purpose in plain words
    for words in ("Reading the mail", "Reading the answer", "Knowledge search"):
        assert words in p
    # average and most expensive Conversation, linked to its run
    assert f'href="/agent?conversation={expensive}"' in p and "ALC-7Q2M9X4K1P3T" in p
    assert "$0.0120" in p  # average of 0.020 and 0.004
    # the price list it is based on
    assert DEFAULT_PRICES["gpt-5.4"].as_of in p and "developers.openai.com" in p
    # the limit editor behind the confirmation dialog
    assert 'action="/agent/budget"' in p and 'class="confirm"' in p
    assert " style=" not in html


def test_an_empty_record_says_so(client, a):
    login(client)
    p = panel(client.get("/agent").text)
    assert "No language-model calls recorded yet" in p
    assert 'action="/agent/budget"' in p


async def test_the_run_view_does_not_repeat_the_panel(client, a):
    from tests.test_web_agent import confirmed

    conversation = await confirmed(a)
    spend_some(a)
    login(client)
    html = client.get(f"/agent?conversation={conversation.id}").text
    assert 'id="agent-run"' in html and 'id="llm-cost"' not in html


def change(client, limit: str, token=None):
    page = client.get("/agent").text
    return client.post(
        "/agent/budget",
        data={"limit": limit, "csrf_token": token if token is not None else csrf_from(page)},
        follow_redirects=False,
    )


async def test_changing_the_limit_is_audited_and_takes_effect_without_restart(client, a):
    login(client)
    meter = LlmMeter(usage=a.usage, settings=a.settings, prices=DEFAULT_PRICES, cache_seconds=0)
    a.usage.add(NOW, cost="0.020000")
    await meter.guard(meter_purpose())

    response = change(client, "0.01")
    assert response.status_code == 303
    assert response.headers["location"] == "/agent?done=budget"
    assert a.settings.values[LIMIT_KEY] == "0.01"
    (row,) = a.settings.audit
    who = (row["actor"], row["key"], row["from"], row["to"])
    assert who == ("admin", LIMIT_KEY, "5.00", "0.01")
    from alc.llm_usage import BudgetExceeded

    with pytest.raises(BudgetExceeded):  # every worker's next check sees it
        await meter.guard(meter_purpose())

    html = client.get("/agent?done=budget").text
    assert "Daily limits changed" in html
    p = panel(html)
    assert "Daily budget reached" in p
    assert re.search(r"admin.*?\$5\.00.*?\$0\.01", p, re.S)  # who, from, to

    assert change(client, "5.00").status_code == 303
    await meter.guard(meter_purpose())
    assert [r["to"] for r in a.settings.audit] == ["0.01", "5.00"]


def meter_purpose():
    from alc.llm_usage import Purpose

    return Purpose.CLASSIFICATION


@pytest.mark.parametrize("bad", ["0", "-2", "abc", "1000.01", "<script>"])
def test_an_invalid_limit_changes_nothing_and_explains(client, a, bad):
    login(client)
    response = change(client, bad)
    assert response.status_code == 400
    assert a.settings.audit == [] and LIMIT_KEY not in a.settings.values
    assert "<script>" not in response.text
    assert (
        "at least $0.01 and at most $1,000" in response.text or "Enter an amount" in response.text
    )


def test_the_limit_needs_a_session_and_a_csrf_token(client, a):
    anonymous = client.post("/agent/budget", data={"limit": "1"}, follow_redirects=False)
    assert anonymous.status_code in (303, 401)
    login(client)
    assert change(client, "1.00", token="wrong").status_code == 403
    assert a.settings.audit == []


def test_the_panel_shows_unknown_cost_for_unpriced_calls(client, a):
    a.usage.add(NOW, "extraction", None, (2_000, 100))
    login(client)
    p = panel(client.get("/agent").text)
    assert "1 call without a price" in p


def test_amounts_are_estimates(client, a):
    spend_some(a)
    login(client)
    p = panel(client.get("/agent").text)
    assert "estimate" in p.lower() and "invoice" in p.lower()
    assert "$5.00" in p  # the default limit


def test_amounts_show_cents_unless_smaller_parts_matter():
    from alc.web.app import _usd

    assert _usd(Decimal("0.01")) == "$0.01"
    assert _usd(Decimal("5")) == "$5.00"
    assert _usd(Decimal("0.0175")) == "$0.0175"
    assert _usd(Decimal("0.004")) == "$0.0040"
    assert _usd(Decimal("1234.5")) == "$1,234.50"
    assert _usd(None) == "unknown"


# --- review 10d: the token cap in the limit editor ------------------------------------------


def change_both(client, limit: str, cap: str):
    page = client.get("/agent").text
    return client.post(
        "/agent/budget",
        data={"limit": limit, "token_cap": cap, "csrf_token": csrf_from(page)},
        follow_redirects=False,
    )


def test_the_editor_offers_the_token_cap(client, a):
    login(client)
    p = panel(client.get("/agent").text)
    assert 'name="token_cap"' in p and 'value="2000000"' in p
    assert "within about 5 minutes after midnight" in p


def test_the_token_cap_is_changed_and_audited_and_an_unchanged_limit_is_not(client, a):
    from alc.llm_usage import TOKEN_CAP_KEY

    login(client)
    assert change_both(client, "5.00", "500,000").status_code == 303
    (row,) = a.settings.audit  # the unchanged $5.00 is not stored or audited again
    assert (row["key"], row["from"], row["to"]) == (TOKEN_CAP_KEY, 2_000_000, 500_000)
    assert a.settings.values[TOKEN_CAP_KEY] == 500_000
    assert LIMIT_KEY not in a.settings.values


@pytest.mark.parametrize(
    ("limit", "cap", "message"),
    [
        ("7.00", "999", "between 1,000 and 100,000,000"),
        ("0.001", "5000", "at least $0.01"),
        ("abc", "x", "Enter an amount"),
    ],
)
def test_nothing_is_stored_when_either_value_is_refused(client, a, limit, cap, message):
    login(client)
    response = change_both(client, limit, cap)
    assert response.status_code == 400
    assert a.settings.audit == [] and a.settings.values == {}
    assert message in response.text
