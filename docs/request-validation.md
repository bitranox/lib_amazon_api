# Request validation

[Back to the README](../README.md)

Amazon's models declare limits on what a request may carry, and the client checks them before it
sends anything, so a value outside them fails at once, naming the field, instead of in a round trip:

| Keyword                                | Applies to | Checked as                                                 |
|----------------------------------------|------------|------------------------------------------------------------|
| `minItems`, `maxItems`                 | lists      | the number of items (a comma-separated query list: values) |
| `uniqueItems`                          | lists      | no item twice, compared as JSON compares them (see below)  |
| `minLength`, `maxLength`               | strings    | the number of code points (`len()`)                        |
| `minimum`, `maximum`                   | numbers    | inclusive bounds                                           |
| `exclusiveMinimum`, `exclusiveMaximum` | numbers    | make the bound beside them exclusive                       |
| `multipleOf`                           | numbers    | a whole multiple of the step, in decimal (`0` counts)      |
| `pattern`                              | strings    | a regex search, see below                                  |

The checks cover path, query and header parameters and every field of a request body at any depth:
fields of models only requests carry, and fields of models answers carry too (an `Address` inside an
order request) when they are sent. Limits on a list's items are checked on each item. A limit on an
alias definition (`MarketplaceId`, `Sku`) applies wherever a field refers to it. A breach raises
`RequestLimitError`, a `ParameterValueError` from `lib_amazon_api.domain.errors`, and nothing is
sent:

```python
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.domain.errors import RequestLimitError

settings = load_settings()
with create_transport(settings) as transport:
    catalog = CatalogItems20220401Client(transport)
    try:  # the model allows one marketplace per search
        catalog.search_catalog_items(marketplace_ids=["A1PA6795UKMFR9", "A13V1IB3VIYZZH"])
    except RequestLimitError as exc:
        print(exc)  # searchCatalogItems: 'marketplaceIds' must hold at most 1 item (maxItems 1 in the model)
        print(exc.operation, exc.field, exc.keyword, exc.bound)  # searchCatalogItems 'marketplaceIds' maxItems 1
```

The message names the operation, the parameter (by its wire name) or `<Model>.<field>`, and the
limit; it never repeats the value, which may be personal data. `exc.keyword` is the limit as a
`LimitKeyword` (`LimitKeyword.MAX_ITEMS` here, a `StrEnum` whose value is the model's keyword) and
`exc.bound` its value in the model: a count or length, a number, the pattern text, or `True` for
`uniqueItems`. A body that also breaks one of the
three body rules (a required field missing, an undeclared field, an unknown enum value) is refused
for that rule with its `TypeError` (see [Calling an API](calling-an-api.md)).

Patterns run in pydantic-core's regex engine (Rust regex), the one pydantic uses: a pattern is
searched for anywhere in the value unless it anchors itself with `^` and `$`, as JSON Schema
defines it; `$` matches only at the very end (a trailing newline does not slip through); `\d`,
`\w` and `\s` match Unicode digits, word characters and spaces; `\p{L}` and other Unicode classes
work; look-around and back-references do not exist in this engine, and the generator refuses a
request pattern that needs them (none of Amazon's does).

`uniqueItems` refuses a list in which an item equals an earlier one; the message names the later
item's index and the earlier one's (`GetSellingPartnerMetricsRequest.metrics[2] must differ from
item [0] (uniqueItems true in the model)`). Items compare as JSON values do: `1` equals `1.0`,
`True` does not equal `1`, an enum member equals its value, and a model, dict or list compares by
its JSON form as the request body sends it (by alias, unset fields left out, object keys in any
order). An empty list and a list of one item pass. Whether Amazon itself refuses a repeated item is
unverified; the check follows the model. `multipleOf` compares the number as written in decimal, so
`0.3` is a multiple of `0.1`; infinity and NaN are multiples of nothing. `minLength` and
`maxLength` written on a list count its items: Amazon's messaging model limits the attachments of
five requests that way, so `sendInvoice`, `confirmCustomizationDetails`, `createLegalDisclosure`,
`CreateWarranty` and `createDigitalAccessKey` refuse a sixth attachment, and `sendInvoice` and
`CreateWarranty` an empty list (`None`, no list at all, passes: the list is optional); the message names the
keyword the model writes (`InvoiceRequest.attachments must hold at most 5 items (maxLength 5 in
the model)`). Whether Amazon itself refuses a sixth attachment is unverified. Any other keyword
written on a kind of value it does not apply to (`pattern` on a number) is left out.

Answers are not held to these limits: an answer with a longer string or a larger number than the
model allows still decodes, as answers do with unknown fields and enum values.
