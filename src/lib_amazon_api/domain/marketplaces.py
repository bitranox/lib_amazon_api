"""Selling regions, their endpoints, and the built-in marketplace table.

Sources (docs/systemdesign/sp-api-facts.md, section 5): the "SP-API Endpoints" page for the
production hosts, the "SP-API sandbox" page for the sandbox hosts, and the "Store identifiers"
page for the 23 marketplace ids. The region of each marketplace follows from the endpoint
table's country lists. The United Kingdom is ``UK`` there, not the ISO code ``GB``.

Five "Non-Amazon" marketplaces follow the stores: ids Amazon gives sales outside its storefronts
(Multi-Channel Fulfillment), which getMarketplaceParticipations lists and getOrders accepts. No
Amazon page lists them; they were measured on one seller account of the EU region (sp-api-facts.md,
section 6), and whether every seller has the same ids is unverified. Their codes add
``-NONAMAZON`` to the store's code, since each shares its country with a store.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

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
    """One Amazon store, or a Non-Amazon marketplace of a store's country.

    Attributes:
        code: The country code the Store identifiers page uses (``DE``, ``UK``); a Non-Amazon
            marketplace adds ``-NONAMAZON`` (``DE-NONAMAZON``).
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
    Marketplace("DE-NONAMAZON", "A38D8NSA03LJTC", "Germany (Non-Amazon)", Region.EU),
    Marketplace("FR-NONAMAZON", "A1ZFFQZ3HTUKT9", "France (Non-Amazon)", Region.EU),
    Marketplace("IT-NONAMAZON", "A62U237T8HV6N", "Italy (Non-Amazon)", Region.EU),
    Marketplace("ES-NONAMAZON", "AFQLKURYRPEL8", "Spain (Non-Amazon)", Region.EU),
    Marketplace("UK-NONAMAZON", "AZMDEXL2RVFNN", "United Kingdom (Non-Amazon)", Region.EU),
)

_BY_CODE: Final[Mapping[str, Marketplace]] = MappingProxyType({m.code: m for m in MARKETPLACES})
_BY_ID: Final[Mapping[str, Marketplace]] = MappingProxyType({m.marketplace_id: m for m in MARKETPLACES})


def resolve_marketplace(code_or_id: str) -> Marketplace:
    """Return the marketplace named by its country code or its marketplace id.

    Codes are matched case-insensitively; ids exactly, as Amazon prints them. Text that is not
    ASCII names no marketplace: Unicode upper-casing would turn some letters into a code's
    (the long s into ``S``).

    Args:
        code_or_id: A code such as ``DE``, ``de`` or ``DE-NONAMAZON``, or an id such as
            ``A1PA6795UKMFR9``.

    Returns:
        The matching marketplace.

    Raises:
        ValueError: The text names no built-in marketplace, or is not ASCII.

    Examples:
        >>> resolve_marketplace("de").marketplace_id
        'A1PA6795UKMFR9'
        >>> resolve_marketplace("ATVPDKIKX0DER").code
        'US'
        >>> resolve_marketplace("de-nonamazon").marketplace_id
        'A38D8NSA03LJTC'
        >>> resolve_marketplace("atvpdkikx0der")
        Traceback (most recent call last):
        ...
        ValueError: unknown marketplace 'atvpdkikx0der': give a code such as DE or a marketplace id
    """
    text = code_or_id.strip()
    found = (_BY_ID.get(text) or _BY_CODE.get(text.upper())) if code_or_id.isascii() else None
    if found is None:
        raise ValueError(f"unknown marketplace {code_or_id!r}: give a code such as DE or a marketplace id")
    return found
