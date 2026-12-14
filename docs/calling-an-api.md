# Calling an API

[Back to the README](../README.md)

Each model file is one package under `lib_amazon_api.apis`, named after the API and its version
(`catalog_items_2022_04_01`, `orders_v0`). Its client is named after the API (`SellersClient`); when
more than one version of an API is generated, every one of its clients names its version
(`CatalogItems20220401Client`, `OrdersV0Client`). Parameters are keyword arguments in snake case,
enumerations are the generated enum classes (each a `StrEnum`, so `str()` and an f-string give the
value Amazon uses), and the answer is a pydantic model:

```python
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.catalog_items_2022_04_01.models import SearchCatalogItemsIdentifiersType
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.domain.errors import ApiError

settings = load_settings()
with create_transport(settings) as transport:
    catalog = CatalogItems20220401Client(transport)
    for page in catalog.iter_search_catalog_items_pages(
        identifiers=["4006381333931"],
        identifiers_type=SearchCatalogItemsIdentifiersType.EAN,
        marketplace_ids=["A1PA6795UKMFR9"],
    ):
        for item in page.items or []:
            print(item.asin)
    try:
        catalog.get_catalog_item(asin="B000UNKNOWN", marketplace_ids=["A1PA6795UKMFR9"])
    except ApiError as exc:
        print(exc.status, [error.code for error in exc.errors])
```

Answers are read leniently: a field Amazon's model marks as required but an answer leaves out comes
back as `None`, so check before you use it; a field the model does not declare is kept in
`model_extra`, and an enum value added after the model was generated stays a plain `str`. A
date-time field reads ISO 8601 and also the `Mon Oct 28 18:49:32 UTC 2019` form some of Amazon's
answers use (as an aware UTC `datetime`). ISO 8601 text with an offset or `Z` gives an aware
`datetime`; a date alone (`2024-01-01`) or a time without an offset gives a naive one, as Amazon
names no zone for it. Any other text that names no time, such as the impossible `2024-02-30`, fails
the answer with `UnexpectedResponseError`; requests send ISO 8601 only. Requests are strict: an
unknown or missing parameter is a `TypeError` before anything is sent.

Amounts Amazon's models type as `BigDecimal` are `decimal.Decimal`, read digit for digit:
`Currency.currency_amount` in the Finances (v0, 2024-06-19, invoices 2026-06-25, remittance
2026-03-17), Transfers and Seller Wallet APIs, the remittance `exchange_rate`, Seller Wallet's
`balance_amount`, `base_rate`, `effective_fx_rate` and `PaymentPreference.value`, Fulfillment
Inbound v0 `Amount.value`, and the amounts, measures, geocodes and tax rate of External
Fulfillment Shipments. Arithmetic mixing one with a float raises `TypeError` (`amount + 1.0`; write
`amount + Decimal("1.0")`). Every other number field stays as Amazon's model types it: Orders v0
`Money.amount` is a `str`, Product Pricing v0 `MoneyType.amount` a `float`. A `Decimal` you send is
written as a JSON number when it has at most 15 significant digits and lies within a double's
range; any other is refused before anything is sent (`ParameterValueError`, below), and
`model_dump_json()` refuses one an answer brought (pydantic's `PydanticSerializationError`, naming
`<Model>.<field>`) rather than round it; `model_dump()` keeps it whole.

A request body is held to
three rules: every field Amazon's model requires is given, no field the model does not declare is
added (unless the model allows undeclared fields), and an enum field holds only values of its enum.
A model only requests carry checks them when you build it (pydantic's `ValidationError`). A model
answers carry too, such as an `Address`, accepts any of them when built, as an answer needs; the
call then refuses the body with a `TypeError` naming `<Model>.<field>` before anything is sent.

Input that cannot be sent is refused before anything is sent, and none of these is an
`AmazonApiError`:

- `TypeError`: an unknown or missing parameter, or a request body that breaks one of the three rules
  above in a model answers carry too.
- `ValueError`: pydantic's `ValidationError` when you build a request-only model from values that
  break those rules, and `ParameterValueError` (in `lib_amazon_api.domain.errors`) for a path value
  that is empty, `.` or `..` (it would name another resource), a datetime without a timezone or a
  number that is NaN or infinite (in a parameter or anywhere in a body: neither can be sent as it
  is), a `Decimal` amount that a JSON number cannot carry exactly (more than 15 significant
  digits, or past a double's range), a header value that is not printable ASCII, a value of a
  comma-separated query parameter
  that holds a comma (it would split into two values), or a value outside a limit the model
  declares (`RequestLimitError`, see [Request validation](request-validation.md)).

Once the request is built, every failure is an `AmazonApiError` (in `lib_amazon_api.domain.errors`):
`AuthenticationError` when Login with Amazon refuses the credentials, when the SP-API refuses a call
twice (the second time with a freshly fetched token), or once with a token that was itself fetched
after an earlier refusal (such a token is kept, and not renewed again: a refusal that a new token
cannot change - a missing role - then costs no token request per call, and a newer token another
process stored in the shared cache is left alone; the message names the possible causes - a role the
application lacks, an API not served on the region's host, or a grantless operation called with a
seller's refresh token - and ends with Amazon's error code and message, for example `... Amazon's
answer: Unauthorized: Access to requested resource is denied.`), when the Tokens API refuses a
Restricted Data Token with 401 or 403 with a fresh access token, or when a token answer gives a
lifetime that is not above zero or longer than one day; `ApiError` with Amazon's `errors` list for
any other refusal, `ThrottledError` when the retries after a 429 ran out (of the SP-API or of Login
with Amazon), `RequestTimeoutError` and `NetworkError` for the connection (`NetworkError` also for
an answer whose content-encoding does not decode: its message then says the answer arrived and the
request may have been carried out, and it is retried like a dropped connection for an idempotent
call; and for an answer larger than 32 MiB once decoded, which is not read and never sent again,
since the same request would get the same answer: its `transient` is False), and `CallTimeoutError` (a `RequestTimeoutError`) when the next rate-limiter wait, backoff or
exchange would overrun `[amazon.http] call_timeout`; the failure it would have retried is its
`__cause__`. `AuthenticationError` with status 200 also says a token answer could not be used: a
Login with Amazon answer without a usable `access_token`, or a Restricted Data Token that is not
printable ASCII text (it could never be sent as a header). `UnexpectedResponseError` is a 2xx answer
that does not fit the operation's model even when read leniently, or that is not UTF-8 JSON, or
holds NaN, Infinity or a number past a double's range (its `problems` name each field and reason, never the value), and
`SandboxOnlyOperationError` a sandbox-only operation (a test-data helper such as
`createSandboxShipment`) called through a transport for production, refused before anything is sent.
Each generated method's docstring lists what it raises. Text from an answer that a message repeats
(Amazon's error code and message, a JSON key named in a problem) has its control characters written
as `\uXXXX` escapes, a word shaped like a token or a client secret replaced with `***`, and is cut
after 500 characters, so `str(exc)` is one printable line that is safe to log.

Operations that take no selling partner authorization (notifications destinations, for example) take
a grantless scope: `create_transport(settings, scope=GrantlessScope.NOTIFICATIONS)`, with
`GrantlessScope` from `lib_amazon_api.domain`. Its other scopes are `CLIENT_CREDENTIAL_ROTATION`
(Application Management `rotateApplicationClientSecret`) and `SHIPMENTS_TRACK` (Tracking
`getShipmentTracking`).

An operation Amazon's model marks deprecated still works and emits a `DeprecationWarning` that
points at the line that called it. Orders v0 `getOrders`, `getOrder`, `getOrderItems`,
`getOrderAddress`, `getOrderBuyerInfo` and `getOrderItemsBuyerInfo`, which these pages use as
examples, are deprecated that way; Orders 2026-01-01 (`orders_2026_01_01`) covers them with
`searchOrders` and `getOrder`, which answer an order with its items and, through `included_data`
(`BUYER`, `RECIPIENT`), its buyer and recipient.
