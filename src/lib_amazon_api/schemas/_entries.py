"""The rows of the schema registry: which module models which report, notification or feed.

``_registry.py`` (generated) holds one row per JSON Schema file of Amazon's spec. A row names the
module under ``lib_amazon_api.schemas`` and the root class or alias in it, and imports neither
until :meth:`SchemaEntry.load` is called, so reading the registry loads none of the 51 modules.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing_extensions import TypeForm

__all__ = [
    "Audience",
    "FeedDocument",
    "FeedSchema",
    "NotificationSchema",
    "ReportSchema",
    "SchemaEntry",
]


class Audience(StrEnum):
    """The kind of account a report is made for, where it decides the report's shape."""

    SELLER = "seller"
    VENDOR = "vendor"


class FeedDocument(StrEnum):
    """Which document of a feed a schema describes."""

    #: The feed the caller builds and uploads.
    FEED = "feed"
    #: One message of the feed.
    MESSAGE = "message"
    #: The processing report Amazon writes for the feed.
    PROCESSING_REPORT = "processing report"


@dataclass(frozen=True, slots=True)
class SchemaEntry:
    """Where the models of one schema file live.

    Attributes:
        module: The module under ``lib_amazon_api.schemas``, for example ``reports.vendor_sales_report``.
        root: The name of the document's root class (or alias) in that module.
    """

    module: str
    root: str

    def load(self) -> TypeForm[object]:
        """Import the module and return the root class (or alias).

        Returns:
            The root type: a model class, or an alias of one (a type alias of a union for a
            document whose root is a ``oneOf``).

        Examples:
            >>> SchemaEntry("reports.vendor_sales_report", "VendorSalesReport").load().__name__
            'VendorSalesReport'
        """
        root: TypeForm[object] = getattr(importlib.import_module(f"lib_amazon_api.schemas.{self.module}"), self.root)
        return root


@dataclass(frozen=True, slots=True)
class ReportSchema(SchemaEntry):
    """The schema of one report type.

    Attributes:
        report_type: The report type, as ``createReport`` names it.
        audience: Seller or vendor where two schemas describe one report type; None where one
            schema serves the type.
    """

    report_type: str
    audience: Audience | None


@dataclass(frozen=True, slots=True)
class NotificationSchema(SchemaEntry):
    """The schema of one notification type in one payload version.

    Attributes:
        notification_type: The notification type in the envelope.
        payload_version: The payload version in the envelope, or None where the schema file
            names none (it then serves the type whatever version a notification carries).
        extra_payload_versions: Further payload versions this schema serves: versions Amazon's
            documentation names for the type while the schema file names ``payload_version``.
            Empty for most rows.
    """

    notification_type: str
    payload_version: str | None
    extra_payload_versions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FeedSchema(SchemaEntry):
    """The schema of one document of a feed type.

    Attributes:
        feed_type: The feed type, as ``createFeed`` names it.
        document: The feed, one of its messages, or its processing report.
    """

    feed_type: str
    document: FeedDocument
