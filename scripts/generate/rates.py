"""Rate and burst of each operation: the model's usage-plan table, the override table, a default.

Amazon writes the usage plan as a Markdown table inside each operation's description, in three
forms (docs/systemdesign/sp-api-facts.md, section 4):

1. ``| Rate (requests per second) | Burst |``, a separator row, one numeric row (307 operations);
   the rate may lack a leading zero (``.5``) and goes down to ``0.0056``.
2. The same table with the placeholder row ``| n | n |`` (5 operations): no rate is stated.
3. ``| Plan type | Rate (requests per second) | Burst |`` with a ``Default`` row and a
   ``Selling partner specific`` row of ``Variable`` (2 operations): the Default row applies.

The per-API rate-limit pages can be newer than the models and add application-wide limits, so
the hand-kept :data:`OVERRIDES` table wins over the model, row by row, each row citing its page.
An operation with no rate anywhere gets :data:`DEFAULT_RATE` / :data:`DEFAULT_BURST`; the
generator lists those operations in its report and never refuses them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "DEFAULT_BURST",
    "DEFAULT_RATE",
    "OVERRIDES",
    "ModelRate",
    "RateDecision",
    "RateOverride",
    "RateParse",
    "decide_rate",
    "parse_model_rate",
]

#: Rate for an operation that states none: one request every two seconds.
DEFAULT_RATE = 0.5
#: Burst for an operation that states none.
DEFAULT_BURST = 1

_NUMBER = r"([0-9]*\.?[0-9]+)"
_SEPARATOR = r"\|[-\s|:]+\|\s*\n"
_TWO_COLUMN = re.compile(r"\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|\s*\n" + _SEPARATOR + r"\|\s*" + _NUMBER + r"\s*\|\s*([0-9]+)\s*\|")
_PLACEHOLDER = re.compile(r"\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|\s*\n" + _SEPARATOR + r"\|\s*n\s*\|\s*n\s*\|")
_PLAN_TABLE = re.compile(r"\|\s*Plan type\s*\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|")
_PLAN_DEFAULT_ROW = re.compile(r"\|\s*Default\s*\|\s*" + _NUMBER + r"\s*\|\s*([0-9]+)\s*\|")
_ANY_RATE_HEADING = re.compile(r"Rate \(requests per second\)")


class RateParse(str, Enum):
    """What the description says about the rate."""

    NUMERIC = "numeric"
    PLACEHOLDER = "placeholder"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class ModelRate:
    """The usage plan parsed from one description.

    Attributes:
        kind: Which form was found.
        rate: Requests per second when ``kind`` is NUMERIC.
        burst: Burst when ``kind`` is NUMERIC.
    """

    kind: RateParse
    rate: float | None = None
    burst: int | None = None


@dataclass(frozen=True, slots=True)
class RateOverride:
    """One row of the hand-kept override table.

    Attributes:
        source: The docs page the row was read from, with its updatedAt stamp.
        rate: Requests per second per account-application pair, or None to keep the model's.
        burst: Burst, or None to keep the model's.
        application_rate: Requests per second across the whole application, or None.
    """

    source: str
    rate: float | None = None
    burst: int | None = None
    application_rate: float | None = None


@dataclass(frozen=True, slots=True)
class RateDecision:
    """The effective usage plan the generator writes into an operation.

    Attributes:
        rate: Requests per second per account-application pair.
        burst: Burst.
        source: ``model``, ``override`` or ``default`` (the RateSource values of the runtime).
        application_rate: The application-wide rate, when known.
    """

    rate: float
    burst: int
    source: str
    application_rate: float | None = None


_CATALOG_ITEMS_PAGE = "https://developer-docs.amazon/sp-api/docs/catalog-items-api-rate-limits.md (updatedAt 2026-09-09)"

#: Rows keyed by (model file name, operationId). A row wins over the model's table. Milestone 3
#: fills in the rows for every API that has a rate-limit page (sp-api-facts.md, section 4).
OVERRIDES: dict[tuple[str, str], RateOverride] = {
    ("catalogItems_2022-04-01.json", "getCatalogItem"): RateOverride(source=_CATALOG_ITEMS_PAGE, application_rate=250.0),
    ("catalogItems_2022-04-01.json", "searchCatalogItems"): RateOverride(source=_CATALOG_ITEMS_PAGE, application_rate=500.0),
}


def parse_model_rate(description: str) -> ModelRate:
    """Parse the usage-plan table out of an operation description.

    Args:
        description: The operation's ``description``.

    Returns:
        The parsed plan; ``kind`` NONE when no table is present.

    Raises:
        ValueError: A rate table is present but in none of the three known forms.

    Examples:
        >>> parse_model_rate("**Usage Plan:**\\n\\n| Rate (requests per second) | Burst |\\n| ---- | ---- |\\n| .5 | 10 |\\n")
        ModelRate(kind=<RateParse.NUMERIC: 'numeric'>, rate=0.5, burst=10)
        >>> parse_model_rate("no plan").kind
        <RateParse.NONE: 'none'>
    """
    numeric = _TWO_COLUMN.search(description)
    if numeric:
        return ModelRate(kind=RateParse.NUMERIC, rate=float(numeric.group(1)), burst=int(numeric.group(2)))
    if _PLACEHOLDER.search(description):
        return ModelRate(kind=RateParse.PLACEHOLDER)
    if _PLAN_TABLE.search(description):
        default_row = _PLAN_DEFAULT_ROW.search(description)
        if default_row:
            return ModelRate(kind=RateParse.NUMERIC, rate=float(default_row.group(1)), burst=int(default_row.group(2)))
    if _ANY_RATE_HEADING.search(description):
        raise ValueError("the description has a rate table in none of the known forms")
    return ModelRate(kind=RateParse.NONE)


def decide_rate(model: ModelRate, override: RateOverride | None) -> RateDecision:
    """Combine the model's plan with an override row and the default.

    Args:
        model: What the description states.
        override: The override row for the operation, or None.

    Returns:
        The effective plan; ``source`` is ``override`` when the row changed rate or burst.

    Examples:
        >>> decide_rate(ModelRate(kind=RateParse.NONE), None)
        RateDecision(rate=0.5, burst=1, source='default', application_rate=None)
        >>> decide_rate(ModelRate(kind=RateParse.NUMERIC, rate=2.0, burst=2), RateOverride(source="p", application_rate=500.0))
        RateDecision(rate=2.0, burst=2, source='model', application_rate=500.0)
    """
    rate, burst, source = model.rate, model.burst, "model"
    if rate is None or burst is None:
        rate, burst, source = DEFAULT_RATE, DEFAULT_BURST, "default"
    if override is None:
        return RateDecision(rate=rate, burst=burst, source=source)
    if override.rate is not None or override.burst is not None:
        rate = override.rate if override.rate is not None else rate
        burst = override.burst if override.burst is not None else burst
        source = "override"
    return RateDecision(rate=rate, burst=burst, source=source, application_rate=override.application_rate)
