"""Language-model prices, as configuration: USD per 1M tokens, with source and date.

Every amount computed from these is an estimate: the provider's invoice is authoritative.
Prices are checked by hand against the provider's official pricing page; `source` and
`as_of` say where and when. A model without a verified price is left out: its calls
still count tokens, their cost shows as "unknown", and the daily token cap
(alc.llm_usage) bounds them.

Override or extend with LLM_PRICES_JSON, e.g.
`{"gpt-5.4": {"input": 2.5, "cached_input": 0.25, "output": 15, "source": "…", "as_of": "…"}}`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from decimal import Decimal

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
    ),
    # Embeddings: input only.
    "text-embedding-3-small": Price(input=Decimal("0.02"), source=PRICING_PAGE, as_of="2026-12-02"),
}

_MILLION = Decimal(1_000_000)


def _decimal(value) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    if number < 0:
        raise ValueError("a price cannot be negative")
    return number


def load_prices(override_json: str = "") -> dict[str, Price]:
    """DEFAULT_PRICES with LLM_PRICES_JSON applied; an invalid override is ignored."""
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
            if model not in prices and "input" not in fields:
                continue  # a new model needs at least its input price
            prices[model] = replace(base, **changes)
    except (ValueError, TypeError, AttributeError) as exc:
        log.warning("llm_prices_override_ignored", error=type(exc).__name__)
        return dict(DEFAULT_PRICES)
    return prices


def price_for(prices: dict[str, Price], model: str) -> Price | None:
    """The price of `model`, or of the longest configured name it starts with (dated
    snapshots such as "gpt-5.4-2026-03-05")."""
    if model in prices:
        return prices[model]
    matches = [name for name in prices if model.startswith(f"{name}-")]
    return prices[max(matches, key=len)] if matches else None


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
