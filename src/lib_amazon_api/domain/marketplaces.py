"""Selling regions, their endpoints, and the built-in marketplace table.

Sources (docs/systemdesign/sp-api-facts.md, section 5): the "SP-API Endpoints" page for the
production hosts, the "SP-API sandbox" page for the sandbox hosts, and the "Store identifiers"
page for the 23 marketplace ids. The region of each marketplace follows from the endpoint
table's country lists. The United Kingdom is ``UK`` there, not the ISO code ``GB``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "MARKETPLACES",
    "Marketplace",
    "Region",
    "resolve_marketplace",
]


class Region(StrEnum):
    """An SP-API selling region; each has one production and one sandbox host.

    Examples:
        >>> Region.EU.endpoint(sandbox=False)
        'https://sellingpartnerapi-eu.amazon.com'
        >>> Region("FE").endpoint(sandbox=True)
        'https://sandbox.sellingpartnerapi-fe.amazon.com'
    """

    NA = "NA"
    EU = "EU"
    FE = "FE"

    def endpoint(self, *, sandbox: bool) -> str:
        """Return the base URL of this region's production or sandbox host.

        Args:
            sandbox: True for the hosted sandbox.

        Returns:
            The https base URL without a trailing slash.
        """
        prefix = "sandbox." if sandbox else ""
        return f"https://{prefix}sellingpartnerapi-{self.value.lower()}.amazon.com"


@dataclass(frozen=True, slots=True)
class Marketplace:
    """One Amazon store.

    Attributes:
        code: The country code the Store identifiers page uses (``DE``, ``UK``).
        marketplace_id: The SP-API marketplace id.
        country: The country name.
        region: The selling region whose endpoint serves the store.
    """

    code: str
    marketplace_id: str
    country: str
    region: Region


MARKETPLACES: tuple[Marketplace, ...] = (
    Marketplace("CA", "A2EUQ1WTGCTBG2", "Canada", Region.NA),
    Marketplace("US", "ATVPDKIKX0DER", "United States of America", Region.NA),
    Marketplace("MX", "A1AM78C64UM0Y8", "Mexico", Region.NA),
    Marketplace("BR", "A2Q3Y263D00KWC", "Brazil", Region.NA),
    Marketplace("IE", "A28R8C7NBKEWEA", "Ireland", Region.EU),
    Marketplace("ES", "A1RKKUPIHCS9HS", "Spain", Region.EU),
    Marketplace("UK", "A1F83G8C2ARO7P", "United Kingdom", Region.EU),
    Marketplace("FR", "A13V1IB3VIYZZH", "France", Region.EU),
    Marketplace("BE", "AMEN7PMS3EDWL", "Belgium", Region.EU),
    Marketplace("NL", "A1805IZSGTT6HS", "Netherlands", Region.EU),
    Marketplace("DE", "A1PA6795UKMFR9", "Germany", Region.EU),
    Marketplace("IT", "APJ6JRA9NG5V4", "Italy", Region.EU),
    Marketplace("SE", "A2NODRKZP88ZB9", "Sweden", Region.EU),
    Marketplace("ZA", "AE08WJ6YKNBMC", "South Africa", Region.EU),
    Marketplace("PL", "A1C3SOZRARQ6R3", "Poland", Region.EU),
    Marketplace("EG", "ARBP9OOSHTCHU", "Egypt", Region.EU),
    Marketplace("TR", "A33AVAJ2PDY3EV", "Turkey", Region.EU),
    Marketplace("SA", "A17E79C6D8DWNP", "Saudi Arabia", Region.EU),
    Marketplace("AE", "A2VIGQ35RCS4UG", "United Arab Emirates", Region.EU),
    Marketplace("IN", "A21TJRUUN4KGV", "India", Region.EU),
    Marketplace("SG", "A19VAU5U5O7RUS", "Singapore", Region.FE),
    Marketplace("AU", "A39IBJ37TRP1C6", "Australia", Region.FE),
    Marketplace("JP", "A1VC38T7YXB528", "Japan", Region.FE),
)

_BY_KEY: dict[str, Marketplace] = {m.code: m for m in MARKETPLACES} | {m.marketplace_id: m for m in MARKETPLACES}


def resolve_marketplace(code_or_id: str) -> Marketplace:
    """Return the marketplace named by its country code or its marketplace id.

    Codes are matched case-insensitively; ids exactly, as Amazon prints them.

    Args:
        code_or_id: A code such as ``DE`` or ``de``, or an id such as ``A1PA6795UKMFR9``.

    Returns:
        The matching marketplace.

    Raises:
        ValueError: The text names no built-in marketplace.

    Examples:
        >>> resolve_marketplace("de").marketplace_id
        'A1PA6795UKMFR9'
        >>> resolve_marketplace("ATVPDKIKX0DER").code
        'US'
    """
    text = code_or_id.strip()
    found = _BY_KEY.get(text) or _BY_KEY.get(text.upper())
    if found is None:
        raise ValueError(f"unknown marketplace {code_or_id!r}: give a code such as DE or a marketplace id")
    return found
