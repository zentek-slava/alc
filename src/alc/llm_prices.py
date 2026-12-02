"""Language-model prices, as configuration: USD per 1M tokens, with source and date.

Every amount computed from these is an estimate: the provider's invoice is authoritative.
Prices are checked by hand against the provider's official pricing page; `source` and
`as_of` say where and when. A model without a verified price is left out: its calls
still count tokens, their cost shows as "unknown", and the daily token cap
(alc.llm_usage) bounds them.

A model's name must match a configured name exactly, or one of that price's `aliases`
(other names for the same model at the same price, such as a dated snapshot; listed only
after checking the pricing page). A sibling such as "gpt-5.4-pro" or "gpt-5.4o" is never
priced as "gpt-5.4": it is unpriced until it is listed.

Override or extend with LLM_PRICES_JSON, e.g.
`{"gpt-5.4": {"input": 2.5, "cached_input": 0.25, "output": 15, "source": "…", "as_of": "…",
"aliases": ["gpt-5.4-2026-03-05"]}}` (aliases given there are added to the listed ones).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

from alc.logging import get_logger

log = get_logger(__name__)

PRICING_PAGE = "https://developers.openai.com/api/docs/pricing"


@dataclass(frozen=True)
class Price:
    """USD per 1M tokens. None: not offered for this model (counted as input / zero)."""

    input: Decimal
    cached_input: Decimal | None = None
    output: Decimal | None = None
    source: str = ""
    as_of: str = ""
    # Prompts above this many input tokens cost more, for the whole call.
    long_context_threshold: int | None = None
    long_context_input_factor: Decimal = Decimal(1)
    long_context_output_factor: Decimal = Decimal(1)
    # Other names of exactly this model at this price (dated snapshots).
    aliases: tuple[str, ...] = ()


DEFAULT_PRICES: dict[str, Price] = {
    # Standard tier, text tokens. Above 272K input tokens: 2x input, 1.5x output.
    "gpt-5.4": Price(
        input=Decimal("2.50"),
        cached_input=Decimal("0.25"),
        output=Decimal("15.00"),
        source=PRICING_PAGE,
        as_of="2026-12-02",
        long_context_threshold=272_000,
        long_context_input_factor=Decimal(2),
        long_context_output_factor=Decimal("1.5"),
        aliases=("gpt-5.4-2026-03-05",),
    ),
    # Embeddings: input only.
    "text-embedding-3-small": Price(input=Decimal("0.02"), source=PRICING_PAGE, as_of="2026-12-02"),
}

_MILLION = Decimal(1_000_000)
# Far above any real price per 1M tokens: a larger value is a typo, not a price.
MAX_PRICE_PER_MILLION = Decimal(10_000)


def _decimal(value) -> Decimal | None:
    """A price from the override: a finite number from 0 to MAX_PRICE_PER_MILLION."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError("a price must be a number")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError("a price must be a number") from None
    if not number.is_finite() or not 0 <= number <= MAX_PRICE_PER_MILLION:
        raise ValueError("a price must be finite, not negative and not absurdly large")
    return number


def _aliases(current: tuple[str, ...], value) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(a, str) and a for a in value):
        raise ValueError("aliases must be a list of model names")
    return tuple(dict.fromkeys([*current, *(a[:100] for a in value)]))


def load_prices(override_json: str = "") -> dict[str, Price]:
    """DEFAULT_PRICES with LLM_PRICES_JSON applied. An invalid override (bad JSON, a
    price that is not a finite number, a wrong shape) is ignored as a whole with a
    warning that names only the error type; start-up never fails because of it."""
    prices = dict(DEFAULT_PRICES)
    if not override_json.strip():
        return prices
    try:
        data = json.loads(override_json)
        for model, fields in data.items():
            base = prices.get(model) or Price(input=Decimal(0))
            changes = {}
            for name in ("input", "cached_input", "output"):
                if name in fields:
                    changes[name] = _decimal(fields[name])
            for name in ("source", "as_of"):
                if name in fields:
                    changes[name] = str(fields[name])[:300]
            if "aliases" in fields:
                changes["aliases"] = _aliases(base.aliases, fields["aliases"])
            if model not in prices and "input" not in fields:
                continue  # a new model needs at least its input price
            prices[model] = replace(base, **changes)
    except (ValueError, TypeError, AttributeError, ArithmeticError) as exc:
        log.warning("llm_prices_override_ignored", error=type(exc).__name__)
        return dict(DEFAULT_PRICES)
    return prices


def price_for(prices: dict[str, Price], model: str) -> Price | None:
    """The price of `model`: its exact name, or a price that lists it as an alias.
    Anything else is unpriced (None), however similar its name."""
    if model in prices:
        return prices[model]
    for price in prices.values():
        if model in price.aliases:
            return price
    return None


def estimate_cost(
    price: Price | None, input_tokens: int, cached_input_tokens: int, output_tokens: int
) -> Decimal | None:
    """Estimated USD for one call; None when the model has no configured price."""
    if price is None:
        return None
    cached = min(max(cached_input_tokens, 0), max(input_tokens, 0))
    uncached = max(input_tokens, 0) - cached
    in_factor = out_factor = Decimal(1)
    if price.long_context_threshold is not None and input_tokens > price.long_context_threshold:
        in_factor, out_factor = price.long_context_input_factor, price.long_context_output_factor
    cached_price = price.cached_input if price.cached_input is not None else price.input
    output_price = price.output if price.output is not None else Decimal(0)
    cost = (
        uncached * price.input * in_factor
        + cached * cached_price * in_factor
        + max(output_tokens, 0) * output_price * out_factor
    ) / _MILLION
    return cost.quantize(Decimal("0.000001"))
