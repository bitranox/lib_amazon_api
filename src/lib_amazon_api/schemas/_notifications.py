"""Read an SP-API notification into its typed model, or into a generic one when no model fits.

The Notifications API delivers to the subscriber's Amazon SQS queue (the message body is the
notification) or Amazon EventBridge bus. :func:`parse_notification` takes the notification's
JSON, reads its type and payload version from the envelope (Amazon spells the envelope in
PascalCase in some schemas and camelCase in others; both are read), picks the model from the
schema registry and validates. A notification the registry has no model for (a type missing
from the pinned spec, a payload version added later) is not an error: its envelope is typed,
its payload stays a JSON value, and :attr:`Notification.has_model` is False.

EventBridge: Amazon's docs show no example event (read 2026-12-13); EventBridge events carry
their content under ``detail``, but that the SP-API notification sits there unchanged is not
confirmed, so the caller unwraps the event and passes the notification.
"""

# No "from __future__ import annotations": the envelope models' annotations (AmazonDatetime) are
# read by pydantic when the classes are made, so their imports stay real imports.
import functools
import typing

import pydantic_core
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from ..apis._runtime import AmazonDatetime
from ..domain.errors import DocumentError
from ._entries import NotificationSchema
from ._registry import NOTIFICATIONS

__all__ = ["Notification", "NotificationEnvelope", "NotificationMetadata", "notification_model", "parse_notification"]

# How many validation problems a refusal names; the rest are counted.
_SHOWN_PROBLEMS = 3
# The members an EventBridge event has and a notification lacks.
_EVENT_KEYS = frozenset({"detail", "detail-type", "source"})


def _either(pascal: str) -> AliasChoices:
    """Accept a member in Amazon's PascalCase spelling and in camelCase."""
    return AliasChoices(pascal, pascal[0].lower() + pascal[1:])


class NotificationMetadata(BaseModel):
    """The envelope's ``NotificationMetadata``: who the notification was published for, and when.

    Unknown members are kept (``model_extra``).

    Attributes:
        application_id: The application the subscription belongs to.
        subscription_id: The subscription.
        publish_time: When Amazon published the notification.
        notification_id: The notification's id, unique per notification.
    """

    model_config = ConfigDict(extra="allow", frozen=True)

    application_id: str | None = Field(default=None, validation_alias=_either("ApplicationId"))
    subscription_id: str | None = Field(default=None, validation_alias=_either("SubscriptionId"))
    publish_time: AmazonDatetime | None = Field(default=None, validation_alias=_either("PublishTime"))
    notification_id: str | None = Field(default=None, validation_alias=_either("NotificationId"))


class NotificationEnvelope(BaseModel):
    """The members every SP-API notification has, in either spelling, with the payload as a JSON value.

    Unknown members are kept (``model_extra``).

    Attributes:
        notification_type: The notification type, for example ``ANY_OFFER_CHANGED``.
        notification_version: The envelope's version.
        payload_version: The payload's version; None where the notification names none.
        event_time: When the event happened.
        notification_metadata: The metadata, or None when absent.
        payload: The payload, as the JSON value it is.
    """

    model_config = ConfigDict(extra="allow", frozen=True)

    notification_type: str = Field(validation_alias=_either("NotificationType"))
    notification_version: str | None = Field(default=None, validation_alias=_either("NotificationVersion"))
    payload_version: str | None = Field(default=None, validation_alias=_either("PayloadVersion"))
    event_time: AmazonDatetime | None = Field(default=None, validation_alias=_either("EventTime"))
    notification_metadata: NotificationMetadata | None = Field(default=None, validation_alias=_either("NotificationMetadata"))
    payload: JsonValue = Field(default=None, validation_alias=_either("Payload"))


class Notification(typing.NamedTuple):
    """A parsed notification.

    Attributes:
        envelope: The typed envelope, with the payload as a JSON value; always there.
        document: The whole notification validated into the model the registry names for its
            type and payload version, or None when the registry has none.
    """

    envelope: NotificationEnvelope
    document: BaseModel | None

    @property
    def has_model(self) -> bool:
        """Whether a model matched; when False only :attr:`envelope` is typed and the payload is untyped JSON."""
        return self.document is not None


def notification_model(notification_type: str, payload_version: str | None) -> NotificationSchema | None:
    """Return the registry row that models a notification type in a payload version, or None.

    A row with a payload version serves that version and its extra payload versions (versions
    Amazon's documentation names for a type whose schema file names another). A row without one
    (the schema file names none) serves the type in any version, unless another row names the
    version.

    Args:
        notification_type: The envelope's notification type.
        payload_version: The envelope's payload version, or None.

    Returns:
        The registry row, or None when no schema in Amazon's spec models it.

    Examples:
        >>> notification_model("LISTINGS_ITEM_ISSUES_CHANGE", "2023-12-13").module
        'notifications.listings_item_issues_change_notification_2023_12_13'
        >>> notification_model("ANY_OFFER_CHANGED", "9.9") is None
        True
        >>> notification_model("FEED_PROCESSING_FINISHED", "1.0") is notification_model("FEED_PROCESSING_FINISHED", "2020-09-04")
        True
    """
    rows = [row for row in NOTIFICATIONS if row.notification_type == notification_type]
    if payload_version is not None:
        named = (row for row in rows if payload_version == row.payload_version or payload_version in row.extra_payload_versions)
        row = next(named, None)
        if row is not None:
            return row
    return next((row for row in rows if row.payload_version is None), None)


@functools.lru_cache(maxsize=64)
def _adapter(row: NotificationSchema) -> TypeAdapter[object]:
    root: TypeAdapter[object] = TypeAdapter(row.load())
    return root


def _problems(error: ValidationError) -> str:
    items = error.errors(include_input=False, include_url=False)
    lines = [f"{'.'.join(str(part) for part in item['loc']) or '<value>'}: {item['msg']}" for item in items[:_SHOWN_PROBLEMS]]
    more = len(items) - _SHOWN_PROBLEMS
    return "; ".join(lines) + (f"; and {more} more" if more > 0 else "")


def _json_object(body: str | bytes | bytearray) -> dict[str, JsonValue]:
    """Read the body as a JSON object; refuse anything else."""
    try:
        parsed = pydantic_core.from_json(body, cache_strings=False, allow_inf_nan=False)
    except ValueError as exc:
        problem = f"not valid JSON: {exc}"
    else:
        if isinstance(parsed, dict):
            return typing.cast("dict[str, JsonValue]", parsed)
        problem = "a JSON value that is not an object"
    raise DocumentError(f"the message body is not an SP-API notification: {problem}")


def _envelope(parsed: dict[str, JsonValue]) -> NotificationEnvelope:
    try:
        return NotificationEnvelope.model_validate(parsed)
    except ValidationError as exc:
        problem = _problems(exc)
    if parsed.keys() >= _EVENT_KEYS:
        problem = "it is an EventBridge event; pass the notification it carries"
    raise DocumentError(f"the message body is not an SP-API notification envelope: {problem}")


def parse_notification(body: str | bytes | bytearray) -> Notification:
    """Parse a notification delivered to an SQS queue: the typed envelope, and the typed document where a model fits.

    Args:
        body: The SQS message body (the notification's JSON). For EventBridge, pass the
            notification the event carries.

    Returns:
        The notification. ``document`` is the model the registry names for the type and payload
        version, or None (``has_model`` False) when it has none; the envelope is typed either way.

    Raises:
        DocumentError: The body is not JSON, not an object, or has no notification type (no
            envelope at all); or a model fits the type and version but the notification does not
            fit it (the message names the fields, never a value).

    Examples:
        >>> body = '{"notificationType": "NEW_TYPE_EXAMPLE", "payloadVersion": "1.0", "payload": {"x": 1}}'
        >>> notification = parse_notification(body)
        >>> notification.has_model, notification.envelope.notification_type, notification.envelope.payload
        (False, 'NEW_TYPE_EXAMPLE', {'x': 1})
    """
    parsed = _json_object(body)
    envelope = _envelope(parsed)
    row = notification_model(envelope.notification_type, envelope.payload_version)
    if row is None:
        return Notification(envelope=envelope, document=None)
    try:
        document = _adapter(row).validate_python(parsed)
    except ValidationError as exc:
        problem = _problems(exc)
    else:
        # Every notification root is a model class (a test pins it for each row).
        return Notification(envelope=envelope, document=typing.cast("BaseModel", document))
    raise DocumentError(f"the {envelope.notification_type} notification does not fit its model {row.root}: {problem}")
