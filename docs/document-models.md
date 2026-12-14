# Reading documents into their models

[Back to the README](../README.md)

Contents:

- [JSON reports](#json-reports)
- [Notifications](#notifications)
- [Listings feeds](#listings-feeds)

`lib_amazon_api.schemas` holds a Pydantic model for every JSON report, notification and feed
schema in Amazon's spec, one module per schema file, generated like the API clients. Report and
notification models only parse: unknown fields are kept, enum values stay open and every field
is optional. The feed models are what you build: unknown fields are refused and required fields
must be given. No model is re-exported from the package (two versions of one document share a
class name); import it from its module, or look it up with the functions below. The Data Kiosk
schemas in the spec are GraphQL files (`spec/schemas/data-kiosk/*.graphql`), not JSON Schema, and
have no models here.

## JSON reports

`ReportContent.rows(model)` hands a downloaded JSON report out row by row: each element of a root
array as its row model, named by the root model's attribute, and each other root member (the
report specification) once, in document order. One row and one 64 KiB piece are held at a time.
`ReportContent.parse(model)` reads the whole report into its root model instead.

```python
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import ReportDocuments
from lib_amazon_api.schemas import report_model
from lib_amazon_api.schemas.reports.seller_sales_and_traffic_report import SalesAndTrafficByAsin, SellerSalesAndTrafficReport

print(report_model("GET_SALES_AND_TRAFFIC_REPORT").__name__)

settings = load_settings()
policy = create_document_policy(settings)  # [amazon.documents]: retries and parse limits
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy)
    with reports.download("amzn1.spdoc.1.4.eu.SALES") as content:
        for name, row in content.rows(SellerSalesAndTrafficReport):
            if isinstance(row, SalesAndTrafficByAsin) and row.sales_by_asin is not None:
                print(name, row.child_asin, row.sales_by_asin.units_ordered)

    with reports.download("amzn1.spdoc.1.4.eu.SALES") as content:
        report = content.parse(SellerSalesAndTrafficReport)
        print(len(report.sales_and_traffic_by_asin or []), "rows")
```

`report_model(report_type, *, audience=None)` finds the root model of a report type; the coupon
performance report has one schema per audience, so it needs `audience=Audience.SELLER` or
`Audience.VENDOR` (`from lib_amazon_api.schemas import Audience`); the text `"vendor"` is refused
with a `TypeError`. Two
limits in `[amazon.documents]` guard against a broken or hostile document: `parse` refuses a
document longer than `max_document_bytes` (32 MiB) before reading the rest, since the whole parse
holds several times that much, and `rows` refuses a row (or other root member) longer than
`max_row_bytes` (1 MiB, about 200 times the largest row in Amazon's examples). The content is read
in the charset the storage service names: UTF-8 (or none, or ASCII) as it is, and one of the
supported single-byte charsets (ISO-8859-x, windows-125x, the DOS code pages, KOI8, the Mac code
pages and a few more; `ISO-8859-1` and `windows-1252` among them) decoded, by `rows` row by row and
by `parse` whole. Any other charset raises `DocumentError`: a multi-byte one such as `Shift_JIS` or
`UTF-16`, an escape-decoding or shift-state one such as `ISO-2022-JP`, and a single-byte one off the
list. So does content that is not a JSON object of rows, is cut short, or has a row that does not
fit its model; the message names the row and the field, never the value.

A feed's processing report reads the same way, through the functions the two methods call:
`parse_document(chunks, model=ListingsFeedProcessingReport, limits=policy.limits)` or `iter_rows(...)`
over `FeedDocuments.result_chunks(feed_document_id)`.

## Notifications

`parse_notification(body)` reads an SQS message body, in either of the two envelope spellings
Amazon uses (`NotificationType` or `notificationType`), into the model of its notification type and
payload version. A type or version with no model is not refused: it comes back with the typed
envelope and its payload as plain JSON values, and `has_model` is false. `FEED_PROCESSING_FINISHED`
and `REPORT_PROCESSING_FINISHED` read into their model at payload version `2020-09-04` (what their
schema files name) and at `1.0` (what Amazon's documentation page names).

```python
from lib_amazon_api.schemas import parse_notification

body = """{"NotificationVersion": "1.0", "NotificationType": "ORDER_CHANGE", "PayloadVersion": "1.0",
"EventTime": "2026-01-02T03:04:05Z", "Payload": {"OrderChangeNotification": {"AmazonOrderId": "123-1234567-1234567"}}}"""

notification = parse_notification(body)
print(notification.envelope.notification_type, notification.has_model, type(notification.document).__name__)
print(notification.envelope.event_time)

unknown = parse_notification('{"notificationType": "A_TYPE_ADDED_LATER", "payload": {"x": 1}}')
print(unknown.has_model, unknown.envelope.payload)
```

A body that is not a JSON object with a notification type raises `DocumentError`, and so does a
known notification that does not fit its model. An EventBridge event is refused with a hint to
pass the notification it carries: Amazon's documentation shows no example of that event, so the
library does not guess where the notification sits in it.

## Listings feeds

`FeedDocuments.upload_listings_feed(header, messages=...)` checks every message against the feed's
models and their limits, writes the `JSON_LISTINGS_FEED` message by message and uploads it with the
content type `application/json; charset=UTF-8`. A message that breaks its model or a limit raises
before anything is sent; a generator of messages keeps the feed out of memory.
`listings_feed_json(header, messages=...)` is the writer alone, for a caller that sends the bytes itself.

```python
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.feeds_2021_06_30.models import CreateFeedSpecification
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import FeedDocuments
from lib_amazon_api.domain import RequestLimitError
from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import Header, MessagesDelete


def deletions(skus: list[str]):
    for number, sku in enumerate(skus, start=1):
        yield MessagesDelete(message_id=number, sku=sku)


settings = load_settings()
policy = create_document_policy(settings)  # [amazon.documents]: retries and parse limits
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    feeds = FeedsClient(transport)
    documents = FeedDocuments(feeds=feeds, transfer=transfer, policy=policy)
    document_id = documents.upload_listings_feed(Header(seller_id="A2EXAMPLESELLER"), messages=deletions(["SKU-1", "SKU-2"]))
    feed = feeds.create_feed(
        body=CreateFeedSpecification(feed_type="JSON_LISTINGS_FEED", marketplace_ids=["A1PA6795UKMFR9"], input_feed_document_id=document_id)
    )
    print(document_id, feed.feed_id)

    try:
        documents.upload_listings_feed(Header(seller_id="A2EXAMPLESELLER"), messages=deletions(["SKU-3", ""]))
    except RequestLimitError as refused:
        print(refused)
```
