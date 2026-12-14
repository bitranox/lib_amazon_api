"""What the production integration tests need: a seller application's credentials, and the guards
that keep a run against a live account read-only.

The production tests run only when both variables are set:

* ``LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE`` names a ``key=value`` file in the format
  :mod:`sandbox_credentials` reads (``client_id``, ``client_secret`` or ``security_key``,
  ``refresh_token``, ``token`` or ``auth_token``).
* ``LIB_AMAZON_API_TEST_PRODUCTION_REGION`` names the seller's region: ``NA``, ``EU`` or ``FE``.

The Listings Items tests need the seller id (the merchant token, the ``SellerId`` on the seller's
own offers; no read operation answers it for the seller directly), from ``LIB_AMAZON_API_TEST_PRODUCTION_SELLER_ID`` or a
``seller_id`` line in the credentials file, and skip without it.

The library's own ``LIB_AMAZON_API___AMAZON__*`` variables are not read here: production
credentials a developer keeps in the environment must not turn an integration run into calls
against a live account.

The account is live, so its data changes between runs and a run must change none of it. Every
generated client gets a :class:`ReadOnlyTransport`, which refuses an operation that is not a GET
before it leaves the process, unless the request carries ``mode=VALIDATION_PREVIEW``: Amazon then
validates the submission and saves nothing (Listings Items putListingsItem and patchListingsItem).
A read Amazon serves as a POST is refused too, so the guard needs no list of operations. A
Restricted Data Token is requested inside the library's own transport, below
the guard: it changes no data. The tests assert only the names of the fields an answer carries,
through :func:`field_names`, never a value: the values change, and orders hold personal data.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from sandbox_credentials import AppCredentials, read_credentials_file

from lib_amazon_api.domain import Region

if TYPE_CHECKING:
    from pydantic import BaseModel

    from lib_amazon_api.application.operations import OperationRequest, RawResponse
    from lib_amazon_api.application.ports import OperationTransport

__all__ = [
    "PRODUCTION_CREDENTIALS_FILE_VARIABLE",
    "PRODUCTION_REGION_VARIABLE",
    "PRODUCTION_SELLER_ID_VARIABLE",
    "VALIDATION_PREVIEW",
    "ProductionAccount",
    "ReadOnlyTransport",
    "WriteRefusedError",
    "field_names",
    "find_production_account",
    "production_section",
]

#: The environment variable naming the production credentials file.
PRODUCTION_CREDENTIALS_FILE_VARIABLE = "LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE"
#: The environment variable naming the seller's region.
PRODUCTION_REGION_VARIABLE = "LIB_AMAZON_API_TEST_PRODUCTION_REGION"
#: The environment variable naming the seller id (merchant token) for the Listings Items tests.
PRODUCTION_SELLER_ID_VARIABLE = "LIB_AMAZON_API_TEST_PRODUCTION_SELLER_ID"
#: The query parameter that makes Amazon validate a submission without saving it.
VALIDATION_PREVIEW = ("mode", "VALIDATION_PREVIEW")


@dataclass(frozen=True, slots=True)
class ProductionAccount:
    """The credentials of an application a seller authorized, the seller's region and id.

    Attributes:
        credentials: The LWA credentials (their repr shows no value).
        region: The region whose production host the tests call.
        seller_id: The merchant token, or None when it is not set (the Listings Items tests skip).
    """

    credentials: AppCredentials
    region: Region
    seller_id: str | None = None


def find_production_account(environ: dict[str, str] | None = None) -> ProductionAccount | str:
    """Return the production account, or why the production tests skip (a reason naming no value).

    Args:
        environ: The environment to read; ``os.environ`` when None.

    Returns:
        The account, or a sentence naming the variable that is missing or wrong.

    Examples:
        >>> find_production_account({})
        'no production account: set LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE and LIB_AMAZON_API_TEST_PRODUCTION_REGION'
        >>> find_production_account({"LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE": "x", "LIB_AMAZON_API_TEST_PRODUCTION_REGION": "MARS"})
        'LIB_AMAZON_API_TEST_PRODUCTION_REGION is not one of NA, EU, FE'
    """
    env = dict(os.environ) if environ is None else environ
    file_name = env.get(PRODUCTION_CREDENTIALS_FILE_VARIABLE, "").strip()
    region_name = env.get(PRODUCTION_REGION_VARIABLE, "").strip().upper()
    if not file_name or not region_name:
        return f"no production account: set {PRODUCTION_CREDENTIALS_FILE_VARIABLE} and {PRODUCTION_REGION_VARIABLE}"
    known = {region.value: region for region in Region}
    if region_name not in known:
        return f"{PRODUCTION_REGION_VARIABLE} is not one of {', '.join(known)}"
    credentials = read_credentials_file(file_name, variable=PRODUCTION_CREDENTIALS_FILE_VARIABLE)
    if isinstance(credentials, str):
        return credentials
    seller_id = env.get(PRODUCTION_SELLER_ID_VARIABLE, "").strip() or credentials.seller_id
    return ProductionAccount(credentials=credentials, region=known[region_name], seller_id=seller_id)


def production_section(account: ProductionAccount, *, restricted_data: dict[str, object]) -> dict[str, object]:
    """Return an ``[amazon]`` section that calls the production host of the account's region.

    The token cache is off, so no file outside the test run is written.

    Args:
        account: The credentials and region.
        restricted_data: The ``[amazon.restricted_data]`` table.

    Returns:
        The section, for :func:`lib_amazon_api.config.settings_from_section`.
    """
    return {
        "client_id": account.credentials.client_id,
        "client_secret": account.credentials.client_secret,
        "refresh_token": account.credentials.refresh_token,
        "region": account.region.value,
        "sandbox": False,
        "application": "lib_amazon_api-integration-tests/1.0",
        "token_cache": {"enabled": False},
        "http": {"max_retries": 2, "request_timeout": 30.0, "call_timeout": 120.0},
        "restricted_data": restricted_data,
    }


class WriteRefusedError(RuntimeError):
    """A production test tried to send a write that is not a validation preview."""

    def __init__(self, *, operation: str, method: str) -> None:
        super().__init__(f"{operation} ({method}) refused: the production tests send GET operations and validation previews only")
        self.operation = operation
        self.method = method


@dataclass(frozen=True, slots=True)
class ReadOnlyTransport:
    """Hands a GET or a validation preview to the transport it wraps and refuses everything else.

    Attributes:
        inner: The library's transport.
    """

    inner: OperationTransport

    def call(self, request: OperationRequest) -> RawResponse:
        """Send ``request`` if it is a GET, or a write that carries ``mode=VALIDATION_PREVIEW``.

        Raises:
            WriteRefusedError: Any other operation; nothing was sent.
        """
        if request.spec.method != "GET" and VALIDATION_PREVIEW not in request.query:
            raise WriteRefusedError(operation=request.spec.operation_id, method=request.spec.method)
        return self.inner.call(request)


def field_names(model: BaseModel) -> frozenset[str]:
    """Return the dotted names of the fields ``model`` carries, by Amazon's names, values dropped.

    A list's items share one name ending in ``[]``, merged over every item.

    Examples:
        >>> from lib_amazon_api.apis.orders_v0.models import Address
        >>> sorted(field_names(Address.model_validate({"Name": "x", "City": "y"})))
        ['City', 'Name']
    """
    return frozenset(_names(model.model_dump(mode="json", by_alias=True, exclude_none=True), prefix=""))


def _names(value: object, *, prefix: str) -> set[str]:
    found: set[str] = set()
    # A JSON-mode dump holds only str keys, lists and scalars, which the casts state.
    if isinstance(value, dict):
        for key, inner in cast("dict[str, object]", value).items():
            name = f"{prefix}{key}"
            found.add(name)
            found |= _names(inner, prefix=f"{name}.")
    elif isinstance(value, list):
        for item in cast("list[object]", value):
            found |= _names(item, prefix=f"{prefix}[].")
    return found
