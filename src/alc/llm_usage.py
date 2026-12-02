"""Language-model usage, its estimated cost, and the daily budget (issue #12).

Every model call (classification, extraction, the resolution tie-break, reply
interpretation, embeddings) is recorded in `llm_usage` from the provider's reported
token counts: purpose, model, tokens, estimated cost (alc.llm_prices), outcome and,
where there is one, the Conversation, Inbound Mail and agent step it served. No prompt
or response text is stored.

Before each call the guard compares today's recorded spend (day boundary
Europe/Berlin) with the daily budget (`app_setting`, changed on the Agent page, read
with a short cache) and with the daily token cap, which also bounds models without a
configured price. At or above either, the call is refused with BudgetExceeded: the
worker then leaves the mail for later without counting an attempt, and work resumes
by itself the next day or once the limit is raised.

The guard is race-tolerant, not exact: workers check and record independently, so
calls already past the check when the limit is reached still finish. The overshoot is
at most one call per worker in flight (a few cents with the configured models).
"""

from __future__ import annotations

import contextlib
import time
import uuid
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from alc.llm_prices import Price, estimate_cost, price_for
from alc.logging import get_logger

log = get_logger(__name__)

LIMIT_KEY = "llm_daily_budget_usd"
TOKEN_CAP_KEY = "llm_daily_token_cap"  # noqa: S105 - a setting name
DEFAULT_LIMIT_USD = Decimal("5.00")
MAX_LIMIT_USD = Decimal(1000)
DEFAULT_TOKEN_CAP = 2_000_000
MIN_TOKEN_CAP = 1_000
MAX_TOKEN_CAP = 100_000_000
WARN_AT = Decimal("0.8")
SETTINGS_CACHE_SECONDS = 10.0  # every pod sees a changed limit within this
BUDGET_RETRY = timedelta(minutes=5)  # how long a refused mail waits before the sweep


class Purpose(StrEnum):
    CLASSIFICATION = "classification"
    EXTRACTION = "extraction"
    RESOLUTION_TIEBREAK = "resolution_tiebreak"
    REPLY_INTERPRETATION = "reply_interpretation"
    EMBEDDING = "embedding"


PURPOSE_NAMES = {
    Purpose.CLASSIFICATION: "Categorising mail",
    Purpose.EXTRACTION: "Reading the mail",
    Purpose.RESOLUTION_TIEBREAK: "Choosing the Customer",
    Purpose.REPLY_INTERPRETATION: "Reading the answer",
    Purpose.EMBEDDING: "Knowledge search",
}


class BudgetExceeded(Exception):
    """Today's spend or tokens reached the daily limit: the call was not made."""


# --- what a call served (set by the worker and the agent's step wrapper) -------------


@dataclass(frozen=True)
class Attribution:
    conversation_id: uuid.UUID | None = None
    inbound_mail_id: uuid.UUID | None = None
    agent_step_key: uuid.UUID | None = None


ATTRIBUTION: ContextVar[Attribution | None] = ContextVar("llm_attribution", default=None)


def current_attribution() -> Attribution:
    return ATTRIBUTION.get() or Attribution()


@contextlib.contextmanager
def attributed(**values) -> Iterator[None]:
    """Attribute model calls inside the block (adds to what is already set)."""
    token = ATTRIBUTION.set(replace(current_attribution(), **values))
    try:
        yield
    finally:
        ATTRIBUTION.reset(token)


# --- the budget --------------------------------------------------------------------------


@dataclass(frozen=True)
class Budget:
    limit_usd: Decimal = DEFAULT_LIMIT_USD
    token_cap: int = DEFAULT_TOKEN_CAP


@dataclass(frozen=True)
class Spend:
    cost_usd: Decimal = Decimal(0)
    tokens: int = 0
    calls: int = 0
    unpriced_calls: int = 0  # calls of a model without a configured price


@dataclass(frozen=True)
class BudgetState:
    budget: Budget
    today: Spend

    @property
    def money_share(self) -> Decimal:
        if self.budget.limit_usd <= 0:
            return Decimal(1)
        return self.today.cost_usd / self.budget.limit_usd

    @property
    def token_share(self) -> Decimal:
        return Decimal(self.today.tokens) / Decimal(max(self.budget.token_cap, 1))

    @property
    def share(self) -> Decimal:
        return max(self.money_share, self.token_share)

    @property
    def reached(self) -> bool:
        return self.share >= 1

    @property
    def warning(self) -> bool:
        return WARN_AT <= self.share < 1


def validate_limit(value: str) -> Decimal:
    """A daily limit in USD from a form: 0 < x <= 1000, two decimals."""
    try:
        number = Decimal(str(value).strip().replace(",", ".").lstrip("$"))
    except (InvalidOperation, ValueError):
        raise ValueError("Enter an amount in US dollars, for example 5.00.") from None
    if not number.is_finite() or number <= 0 or number > MAX_LIMIT_USD:
        raise ValueError("The daily limit must be more than $0 and at most $1,000.")
    return number.quantize(Decimal("0.01"))


def validate_token_cap(value: str) -> int:
    text = str(value).strip().replace(",", "").replace(".", "").replace(" ", "")
    if not text.isdigit():
        raise ValueError("Enter a whole number of tokens, for example 2000000.")
    number = int(text)
    if not MIN_TOKEN_CAP <= number <= MAX_TOKEN_CAP:
        raise ValueError("The daily token cap must be between 1,000 and 100,000,000.")
    return number


def berlin_day_start(now: datetime) -> datetime:
    """Midnight Europe/Berlin of `now`'s day, in UTC."""
    from alc.domain.orders import BERLIN

    local = now.astimezone(BERLIN)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


class LlmMeter:
    """The guard before, and the record after, every model call."""

    def __init__(
        self,
        *,
        usage,  # alc.db.llm_usage.SqlUsageStore
        settings,  # alc.db.llm_usage.SqlAppSettings
        prices: dict[str, Price],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        cache_seconds: float = SETTINGS_CACHE_SECONDS,
    ) -> None:
        self._usage = usage
        self._settings = settings
        self._prices = prices
        self._clock = clock
        self._monotonic = monotonic
        self._cache_seconds = cache_seconds
        self._cached: tuple[float, Budget] | None = None

    async def budget(self) -> Budget:
        now = self._monotonic()
        if self._cached is not None and now - self._cached[0] < self._cache_seconds:
            return self._cached[1]
        budget = await read_budget(self._settings)
        self._cached = (now, budget)
        return budget

    async def state(self) -> BudgetState:
        budget = await self.budget()
        today = await self._usage.spend_since(berlin_day_start(self._clock()))
        return BudgetState(budget, today)

    async def guard(self, purpose: Purpose) -> None:
        """Refuse the call when today's budget is used up. Fails open on a database
        error: the call is then made (and recorded when the database is back)."""
        try:
            state = await self.state()
        except Exception as exc:
            log.warning("llm_budget_check_failed", error=type(exc).__name__)
            return
        if state.reached:
            log.info("llm_budget_reached", purpose=purpose.value)
            raise BudgetExceeded(purpose.value)

    async def record(
        self,
        purpose: Purpose,
        model: str,
        *,
        input_tokens: int = 0,
        cached_input_tokens: int = 0,
        output_tokens: int = 0,
        outcome: str = "ok",
    ) -> None:
        """One llm_usage row; never raises (cost recording must not fail a call)."""
        who = current_attribution()
        cost = self._cost(model, input_tokens, cached_input_tokens, output_tokens)
        try:
            await self._usage.record(
                purpose=purpose.value,
                model=model,
                input_tokens=input_tokens,
                cached_input_tokens=cached_input_tokens,
                output_tokens=output_tokens,
                estimated_cost_usd=cost,
                conversation_id=who.conversation_id,
                inbound_mail_id=who.inbound_mail_id,
                agent_step_key=who.agent_step_key,
                outcome=outcome,
            )
        except Exception as exc:
            log.warning("llm_usage_not_recorded", purpose=purpose.value, error=type(exc).__name__)


    def _cost(self, model: str, *tokens: int) -> Decimal | None:
        """The estimate, or None (unpriced: the token cap bounds it) when the configured
        price cannot produce a finite amount."""
        try:
            cost = estimate_cost(price_for(self._prices, model), *tokens)
        except ArithmeticError:
            cost = None
        else:
            if cost is None or cost.is_finite():
                return cost
        log.warning("llm_price_unusable", model=model[:100])
        return None


async def read_budget(settings) -> Budget:
    values = await settings.get_many([LIMIT_KEY, TOKEN_CAP_KEY])
    limit, cap = DEFAULT_LIMIT_USD, DEFAULT_TOKEN_CAP
    try:
        if values.get(LIMIT_KEY) is not None:
            limit = validate_limit(str(values[LIMIT_KEY]))
    except ValueError:
        log.warning("llm_budget_setting_invalid", key=LIMIT_KEY)
    try:
        if values.get(TOKEN_CAP_KEY) is not None:
            cap = validate_token_cap(str(values[TOKEN_CAP_KEY]))
    except ValueError:
        log.warning("llm_budget_setting_invalid", key=TOKEN_CAP_KEY)
    return Budget(limit, cap)


def usage_numbers(usage) -> tuple[int, int, int]:
    """(input, cached input, output) tokens from an OpenAI `usage` object or dict."""
    if usage is None:
        return 0, 0, 0

    def get(obj, name):
        if obj is None:
            return None
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    prompt = int(get(usage, "prompt_tokens") or get(usage, "input_tokens") or 0)
    output = int(get(usage, "completion_tokens") or get(usage, "output_tokens") or 0)
    details = get(usage, "prompt_tokens_details") or get(usage, "input_tokens_details")
    cached = int(get(details, "cached_tokens") or 0)
    return prompt, cached, output


# --- the Agent page's cost panel -----------------------------------------------------------


@dataclass(frozen=True)
class CostOverview:
    summary: object  # alc.db.llm_usage.UsageSummary
    state: BudgetState
    prices: dict[str, Price]
    changes: list[dict]  # recent limit changes: actor, at, key, from, to


class CostService:
    """What the Agent page shows about language-model cost, and the limit editor.

    A change is stored in `app_setting` and audited (who, from, to); workers read it
    within SETTINGS_CACHE_SECONDS, so it takes effect without a restart."""

    def __init__(
        self,
        *,
        usage,  # alc.db.llm_usage.SqlUsageStore
        settings,  # alc.db.llm_usage.SqlAppSettings
        prices: dict[str, Price],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._usage = usage
        self._settings = settings
        self._prices = prices
        self._clock = clock

    async def overview(self) -> CostOverview:
        summary = await self._usage.summary(self._clock())
        budget = await read_budget(self._settings)
        return CostOverview(
            summary=summary,
            state=BudgetState(budget, summary.today),
            prices=self._prices,
            changes=await self._settings.changes(limit=5),
        )

    async def set_limit(self, text: str, actor: str) -> Decimal:
        value = validate_limit(text)
        current = (await read_budget(self._settings)).limit_usd
        await self._settings.set(LIMIT_KEY, str(value), actor, previous=str(current))
        log.info("llm_budget_changed", key=LIMIT_KEY)
        return value

    async def set_token_cap(self, text: str, actor: str) -> int:
        value = validate_token_cap(text)
        current = (await read_budget(self._settings)).token_cap
        await self._settings.set(TOKEN_CAP_KEY, value, actor, previous=current)
        log.info("llm_budget_changed", key=TOKEN_CAP_KEY)
        return value
