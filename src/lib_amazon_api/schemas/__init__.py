"""Typed models of the documents the SP-API carries: reports, notifications and feeds.

Every module under ``reports``, ``notifications`` and ``feeds``, and ``_registry``, is written by
``scripts/generate_schemas.py`` from the JSON Schema files of Amazon's spec; do not edit them by
hand. Import a model from its module, for example
``from lib_amazon_api.schemas.reports.vendor_sales_report import VendorSalesReport``. No model is
re-exported here: root classes of two versions of one document share a name.

Report and notification models only parse: unknown fields are kept, enum values stay open and
every field is optional, because Amazon's own examples break the schemas in places. The feed and
feed message models are what a caller builds: unknown fields are refused, enum values are strict
and required fields must be given.

The functions here read and write the documents through those models, and load none of them
until asked:

- Reports and the feed processing report: :func:`report_model` finds a report type's root
  model; :func:`parse_document` validates a whole document (up to a byte limit) and
  :func:`iter_rows` hands it out row by row, with flat memory.
- Notifications: :func:`parse_notification` reads an SQS message body into its model, or into
  the typed envelope alone when no model fits (:attr:`Notification.has_model`).
- Feeds: :func:`listings_feed_json` writes a ``JSON_LISTINGS_FEED`` piece by piece after checking
  every message against its model and limits.
"""

from __future__ import annotations

from ._entries import Audience
from ._feeds import LISTINGS_FEED_CONTENT_TYPE, LISTINGS_FEED_TYPE, listings_feed_json
from ._notifications import Notification, NotificationEnvelope, NotificationMetadata, notification_model, parse_notification
from ._reading import DocumentPart, iter_rows, parse_document, report_model

__all__ = [
    "LISTINGS_FEED_CONTENT_TYPE",
    "LISTINGS_FEED_TYPE",
    "Audience",
    "DocumentPart",
    "Notification",
    "NotificationEnvelope",
    "NotificationMetadata",
    "iter_rows",
    "listings_feed_json",
    "notification_model",
    "parse_document",
    "parse_notification",
    "report_model",
]
