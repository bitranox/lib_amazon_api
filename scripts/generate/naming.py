"""Python names for the JSON names, operation ids and file names in Amazon's models.

Every generated identifier comes from here, so one rule decides how ``marketplaceIds``,
``x-amzn-IdempotencyKey``, ``type`` or ``catalogItems_2022-04-01.json`` are spelt in Python.
"""

from __future__ import annotations

import builtins
import keyword
import re

from pydantic import BaseModel

__all__ = [
    "api_name",
    "class_name",
    "client_class_name",
    "enum_member_name",
    "package_name",
    "pascal_case",
    "safe_identifier",
    "schema_module_name",
    "schema_root_name",
    "snake_case",
]

# Names a generated attribute, parameter or method must not take as they are: Python keywords,
# builtins (shadowing them confuses readers and linters), and every attribute pydantic's
# BaseModel already defines (a field named ``json`` or ``copy`` would hide the method).
_RESERVED = frozenset(keyword.kwlist) | frozenset(keyword.softkwlist) | frozenset(dir(builtins)) | frozenset(dir(BaseModel)) | {"self", "cls"}

# Single letters that read like digits (pycodestyle E741): an enum member named I or O gets an
# underscore, as a reserved name does.
_AMBIGUOUS = frozenset({"I", "O", "l"})

_NON_WORD = re.compile(r"[^0-9A-Za-z]+")
_LOWER_UPPER = re.compile(r"([a-z0-9])([A-Z])")
# A match starts only where a run of capitals starts: started at every capital, it would scan the
# rest of the run from each one. The matches are the same, since a run that matches from a later
# capital also matches from its first.
_ACRONYM_WORD = re.compile(r"(?<![A-Z])([A-Z]+)([A-Z][a-z])")
_UNDERSCORES = re.compile(r"_+")


def snake_case(name: str) -> str:
    """Return ``name`` in snake_case.

    Args:
        name: A camelCase, PascalCase, kebab-case or mixed name.

    Returns:
        The lower-case name with words joined by single underscores; a leading digit gets an
        ``n`` prefix so the result can be an identifier.

    Examples:
        >>> snake_case("marketplaceIds"), snake_case("NextToken"), snake_case("x-amzn-IdempotencyKey")
        ('marketplace_ids', 'next_token', 'x_amzn_idempotency_key')
        >>> snake_case("ASIN"), snake_case("HTTPServerError"), snake_case("2022-04-01")
        ('asin', 'http_server_error', 'n2022_04_01')
    """
    text = _ACRONYM_WORD.sub(r"\1_\2", name)
    text = _LOWER_UPPER.sub(r"\1_\2", text)
    text = _UNDERSCORES.sub("_", _NON_WORD.sub("_", text)).strip("_").lower()
    if not text:
        raise ValueError(f"cannot derive a name from {name!r}")
    return f"n{text}" if text[0].isdigit() else text


def pascal_case(name: str) -> str:
    """Return ``name`` in PascalCase, keeping the capitals it already has.

    Examples:
        >>> pascal_case("searchCatalogItems"), pascal_case("item_relationship"), pascal_case("ItemASIN")
        ('SearchCatalogItems', 'ItemRelationship', 'ItemASIN')
    """
    parts = [part for part in _NON_WORD.sub(" ", name).replace("_", " ").split(" ") if part]
    if not parts:
        raise ValueError(f"cannot derive a name from {name!r}")
    text = "".join(part[0].upper() + part[1:] for part in parts)
    return f"N{text}" if text[0].isdigit() else text


def safe_identifier(name: str) -> str:
    """Append an underscore when ``name`` is a keyword, a builtin or a BaseModel attribute.

    Examples:
        >>> safe_identifier("type"), safe_identifier("id"), safe_identifier("json"), safe_identifier("asin")
        ('type_', 'id_', 'json_', 'asin')
    """
    return f"{name}_" if name in _RESERVED else name


def enum_member_name(value: str) -> str:
    """Return the member name for an enum value.

    Examples:
        >>> enum_member_name("productTypes"), enum_member_name("PT01"), enum_member_name("")
        ('PRODUCT_TYPES', 'PT01', 'EMPTY')
        >>> enum_member_name("2D")
        'VALUE_2_D'
    """
    if value == "":
        return "EMPTY"
    text = snake_case(value).upper()
    if text.startswith("N") and value[:1].isdigit():
        text = "VALUE_" + text[1:]
    return text if text not in _RESERVED and text not in _AMBIGUOUS else f"{text}_"


def class_name(name: str) -> str:
    """Return the PascalCase class name of a definition; one a builtin holds gets ``Model`` appended.

    A trailing underscore (as for attributes) would break the CapWords naming rule, and a class
    named ``Warning`` would hide the builtin exception in the generated module.

    Examples:
        >>> class_name("Warning"), class_name("item_summary"), class_name("ItemASIN")
        ('WarningModel', 'ItemSummary', 'ItemASIN')
    """
    text = pascal_case(name)
    return f"{text}Model" if text in _RESERVED else text


_API_MODEL_SUFFIX = re.compile(r"[-_]?ApiModel$")


def api_name(file_stem: str, version: str) -> str:
    """Return the API one model file describes, in snake case: its file name without the version.

    The version is taken from ``info.version``, never parsed from the file name, because the
    names follow no single pattern; a copy of the version at the end of the stem is dropped, and
    so is an ``ApiModel`` suffix (Amazon's folder naming, which one file name repeats).

    Examples:
        >>> api_name("catalogItems_2022-04-01", "2022-04-01"), api_name("catalogItemsV0", "v0")
        ('catalog_items', 'catalog_items')
        >>> api_name("InvoicesApiModel_2024-06-19", "2024-06-19")
        'invoices'
    """
    base = file_stem
    lowered_version = version.lower()
    for candidate in (lowered_version, lowered_version.lstrip("v")):
        if candidate and base.lower().endswith(candidate) and len(base) > len(candidate):
            base = base[: -len(candidate)].rstrip("-_ ")
            # "deliveryShipmentInvoiceV2022-07-01": the V belongs to the version, not the name.
            if base[-1:] in {"V", "v"} and len(base) > 1:
                base = base[:-1]
            break
    return snake_case(_API_MODEL_SUFFIX.sub("", base) or base)


def package_name(file_stem: str, version: str) -> str:
    """Return the Python package of one model file: its API name plus its ``info.version``.

    Examples:
        >>> package_name("catalogItems_2022-04-01", "2022-04-01")
        'catalog_items_2022_04_01'
        >>> package_name("catalogItemsV0", "v0"), package_name("fbaInbound", "v1")
        ('catalog_items_v0', 'fba_inbound_v1')
        >>> package_name("deliveryShipmentInvoiceV2022-07-01", "2022-07-01")
        'delivery_shipment_invoice_2022_07_01'
    """
    version_part = snake_case(version).removeprefix("n")
    return f"{api_name(file_stem, version)}_{version_part}"


def client_class_name(file_stem: str, version: str, *, versioned: bool) -> str:
    """Return the client class of one model file.

    An API generated in one version gets its plain name; when the generated set holds more than
    one version of it, every one of them carries its version, so no two clients share a name and
    adding a version never renames an existing client to the plain one.

    Examples:
        >>> client_class_name("sellers", "v1", versioned=False)
        'SellersClient'
        >>> client_class_name("ordersV0", "v0", versioned=True), client_class_name("orders_2026-01-01", "2026-01-01", versioned=True)
        ('OrdersV0Client', 'Orders20260101Client')
    """
    name = package_name(file_stem, version) if versioned else api_name(file_stem, version)
    return pascal_case(name) + "Client"


# A schema file name's trailing version (a date or vN) and the word "schema" before it describe the
# file, not the document; the root class drops both, the module name keeps them.
_SCHEMA_VERSION = re.compile(r"[-_](\d{4}-\d{2}-\d{2}|v\d+)$")
_SCHEMA_WORD = re.compile(r"[-_]schema$")


def schema_module_name(file_stem: str) -> str:
    """Return the module of one JSON Schema file: its stem in snake case, version included.

    Examples:
        >>> schema_module_name("ListingsItemIssuesChangeNotification_2023-12-13")
        'listings_item_issues_change_notification_2023_12_13'
        >>> schema_module_name("listings-feed-schema-v2"), schema_module_name("B2bAnyOfferChangedNotification")
        ('listings_feed_schema_v2', 'b2b_any_offer_changed_notification')
    """
    return snake_case(file_stem)


def schema_root_name(file_stem: str) -> str:
    """Return the root class of one JSON Schema file: its stem in PascalCase without its version and the word "schema".

    Two files of one document in different versions get the same root class, told apart by
    their modules.

    Examples:
        >>> schema_root_name("ListingsItemIssuesChangeNotification_2023-12-13"), schema_root_name("accountHealthReport-2020-11-18")
        ('ListingsItemIssuesChangeNotification', 'AccountHealthReport')
        >>> schema_root_name("listings-feed-message-schema-v2"), schema_root_name("vendorSalesReport")
        ('ListingsFeedMessage', 'VendorSalesReport')
    """
    return class_name(_SCHEMA_WORD.sub("", _SCHEMA_VERSION.sub("", file_stem)))
