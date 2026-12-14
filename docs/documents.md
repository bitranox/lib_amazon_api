# Feed and report documents

[Back to the README](../README.md)

The content of a feed or a report travels through a presigned URL, outside the SP-API.
`lib_amazon_api.documents` moves it in 64 KiB pieces, so memory stays flat whatever the size:

```python
from pathlib import Path

from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.feeds_2021_06_30.models import CreateFeedSpecification
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments

settings = load_settings()
policy = create_document_policy(settings)  # [amazon.documents]: retries and parse limits
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    feeds = FeedsClient(transport)
    document_id = FeedDocuments(feeds=feeds, transfer=transfer, policy=policy).upload(Path("listings.json"), content_type="application/json; charset=UTF-8")
    feed = feeds.create_feed(
        body=CreateFeedSpecification(feed_type="JSON_LISTINGS_FEED", marketplace_ids=["A1PA6795UKMFR9"], input_feed_document_id=document_id)
    )
    print(feed.feed_id)

    reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy)
    written = reports.save("amzn1.spdoc.1.4.eu.EXAMPLE", target=Path("report.tsv"))
    print(written, "bytes")

    with reports.download("amzn1.spdoc.1.4.eu.EXAMPLE") as content:
        print(content.charset)  # for example "UTF-8"; None when the storage service names none
        content.save(Path("report.tsv"))
```

`upload` takes a file, bytes or an iterable of bytes. `save` writes to a temporary file beside the
target and replaces the target only when the document is complete; `chunks` hands the content over
piece by piece instead. On POSIX the saved file is mode 0600, readable by its owner only (a report
can carry personal data), also when it replaces a file that had another mode; on Windows it takes
the access list of its folder. GZIP content is decompressed; any other compression, damaged content or a
refusal by the storage service raises `DocumentError`.

The content stays bytes; the library never decodes it to text. `download` starts the transfer and
returns a `ReportContent` once the storage service has answered, so its `content_type` (the header
as sent, or `None`) and `charset` (that header's `charset` parameter, unquoted and as written, or
`None` when there is none) can be read before the content; then iterate it or `save` it, inside a
`with` block that releases the connection. Measured: production settlement reports (flat file and
XML) answer `text/plain; charset=UTF-8`; the sandbox's report documents name no charset; other
report types are unverified.

A transfer that fails with HTTP 500, 502, 503 or 504 from the storage service, a dropped connection
or a socket timeout is retried, as `[amazon.documents]` says: up to `max_retries` retries for the
whole download or upload, each after a backoff (half of `min(backoff_cap, backoff_base * 2**(n-1))`
plus a random share of the other half). `[amazon.documents] socket_timeout` bounds each socket
operation of a transfer. Another 4xx, damaged content and an unknown compression are raised at
once.

- A download (`save`, `chunks`, iterating a `ReportContent`, `save_result`, `result_chunks`)
  continues from the next byte it has not received, asking with `Range: bytes=<n>-`. A 206 answer
  whose `Content-Range` starts there is read on; a 200 answer (a storage service that ignores the
  range) is read from the start with the first `n` bytes dropped; a 206 that starts elsewhere
  raises `DocumentError`. GZIP decompression goes on across the break with the same state, and a
  caller iterating the content sees no break. Measured: sandbox report URLs and production
  settlement report URLs answer a Range with 206; other report types and feed results are
  unverified, which is what the fallback is for.
- A presigned URL expires after 5 minutes (Amazon's Feeds and Reports models). A download uses
  its URL again while it is younger than 4 minutes (`URL_REUSE_SECONDS`) and otherwise asks
  `getReportDocument` or `getFeedDocument` for a fresh one. A 403 from the storage service gets one
  fresh URL at once (it counts as a retry); a second 403 is raised.
- An upload is sent again whole, to the same URL, only while that URL is younger than 4 minutes;
  it never creates a second feed document. When no retry is left, the URL is too old, or the
  content cannot be read again, `upload` raises `DocumentError` naming the feed document, for
  example `the upload of feed document amzn1.tortuga.4.eu.EXAMPLE failed (...); its URL would be
  older than 240 seconds, and a new URL would mean a new feed document: call upload() again, which
  creates a new feed document`. A file, bytes and an iterable given without `size` (spooled to a
  temporary file before `createFeedDocument`) are sent again; an iterable given with `size` is read
  once and its upload is not retried. A 403 on an upload is not sent again either: the storage
  service answers it to an expired URL, which a machine that was suspended or paused can meet
  before 4 minutes have passed on the library's clock. `upload` then raises `DocumentError` with
  status 403, naming the feed document and saying to call `upload()` again.
- A `DocumentTransfer` of your own receives `start=` only when a download continues; one written
  without that keyword still downloads, but a resume then fails with its `TypeError`. The retries
  and parse limits are not the transfer's: `FeedDocuments` and `ReportDocuments` take them as
  `policy=`, which `create_document_policy(settings)` builds from `[amazon.documents]`, so a
  transfer of your own, or a wrapper around the library's, keeps the configured values.
