"""Notifications read into their typed models, or into the typed envelope alone; listings feeds written from their models.

Amazon's examples in the schema files are the fixtures; a notification type whose file holds no
example gets the smallest envelope its file allows, in that file's spelling.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from generate.naming import schema_module_name
from pydantic import BaseModel, ValidationError

from lib_amazon_api.domain import DocumentError, RequestLimitError
from lib_amazon_api.schemas import (
    LISTINGS_FEED_CONTENT_TYPE,
    Notification,
    NotificationEnvelope,
    listings_feed_json,
    notification_model,
    parse_notification,
)
from lib_amazon_api.schemas._registry import NOTIFICATIONS
from lib_amazon_api.schemas.feeds.listings_feed_message_schema_v2 import ListingsFeedMessageDelete, ListingsFeedMessageUpdate
from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import Header, ListingsFeed, MessagesDelete, MessagesUpdate

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lib_amazon_api.schemas._entries import NotificationSchema

SPEC = Path(__file__).resolve().parent.parent / "spec" / "schemas"


def _file_of(row: NotificationSchema) -> Path:
    return next(path for path in (SPEC / "notifications").glob("*.json") if f"notifications.{schema_module_name(path.stem)}" == row.module)


def _pascal(row: NotificationSchema) -> bool:
    model = row.load()
    assert isinstance(model, type)
    assert issubclass(model, BaseModel)
    return any(field.validation_alias == "NotificationType" for field in model.model_fields.values())


def _envelope(row: NotificationSchema, *, payload: Any = None, version: str | None = "keep") -> dict[str, Any]:
    names = ("NotificationType", "PayloadVersion", "EventTime", "Payload") if _pascal(row) else ("notificationType", "payloadVersion", "eventTime", "payload")
    body: dict[str, Any] = {names[0]: row.notification_type, names[2]: "2026-01-02T03:04:05Z", names[3]: {} if payload is None else payload}
    chosen = row.payload_version if version == "keep" else version
    if chosen is not None:
        body[names[1]] = chosen
    return body


def _examples() -> Iterator[tuple[str, dict[str, Any]]]:
    for row in NOTIFICATIONS:
        for index, example in enumerate(json.loads(_file_of(row).read_text(encoding="utf-8")).get("examples", [])):
            yield f"{row.module}[{index}]", example


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("name", "example"), list(_examples()), ids=[name for name, _ in _examples()])
def test_every_amazon_example_notification_reads_into_the_model_its_registry_row_names(name: str, example: dict[str, Any]) -> None:
    notification = parse_notification(json.dumps(example).encode())

    row = notification_model(notification.envelope.notification_type, payload_version=notification.envelope.payload_version)
    assert row is not None
    assert f"{row.module}[" in name
    assert notification.has_model
    assert type(notification.document) is row.load()
    assert notification.envelope.payload == example.get("Payload", example.get("payload"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("row", NOTIFICATIONS, ids=lambda row: row.module)
def test_every_notification_type_reads_from_its_own_envelope_spelling_and_its_root_is_a_model_class(row: NotificationSchema) -> None:
    notification = parse_notification(json.dumps(_envelope(row)))

    assert notification.has_model
    assert isinstance(notification.document, BaseModel)
    assert type(notification.document) is row.load()
    assert notification.envelope.event_time == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.mark.os_agnostic
def test_a_notification_type_without_a_model_comes_back_with_its_typed_envelope_and_raw_payload() -> None:
    body = {
        "NotificationVersion": "1.0",
        "NotificationType": "ACCOUNT_STATUS_CHANGED",
        "PayloadVersion": "1.0",
        "EventTime": "2026-01-02T03:04:05.123Z",
        "Payload": {"accountStatusChangeNotification": {"previousAccountStatus": "NORMAL", "currentAccountStatus": "AT_RISK"}},
        "NotificationMetadata": {
            "ApplicationId": "amzn1.sp.solution.example",
            "SubscriptionId": "sub-1",
            "PublishTime": "2026-01-02T03:04:06Z",
            "NotificationId": "n-1",
        },
        "FutureField": True,
    }

    notification = parse_notification(json.dumps(body))

    assert notification == Notification(envelope=notification.envelope, document=None)
    assert not notification.has_model
    envelope = notification.envelope
    assert (envelope.notification_type, envelope.notification_version, envelope.payload_version) == ("ACCOUNT_STATUS_CHANGED", "1.0", "1.0")
    assert envelope.payload == body["Payload"]
    assert envelope.model_extra == {"FutureField": True}
    assert envelope.notification_metadata is not None
    assert (envelope.notification_metadata.notification_id, envelope.notification_metadata.publish_time) == ("n-1", datetime(2026, 1, 2, 3, 4, 6, tzinfo=UTC))


@pytest.mark.os_agnostic
def test_a_payload_version_the_registry_lacks_comes_back_without_a_model_and_an_exact_version_wins() -> None:
    issues = [row for row in NOTIFICATIONS if row.notification_type == "LISTINGS_ITEM_ISSUES_CHANGE"]
    later = _envelope(issues[0], version="2099-01-01")

    assert not parse_notification(json.dumps(later)).has_model
    assert [notification_model("LISTINGS_ITEM_ISSUES_CHANGE", payload_version=row.payload_version) for row in issues] == issues
    assert notification_model("ANY_OFFER_CHANGED", payload_version=None) is None


@pytest.mark.os_agnostic
def test_a_row_without_a_payload_version_serves_its_type_in_any_version() -> None:
    (row,) = [row for row in NOTIFICATIONS if row.notification_type == "B2B_ANY_OFFER_CHANGED"]

    assert row.payload_version is None
    assert notification_model("B2B_ANY_OFFER_CHANGED", payload_version="1.0") is row
    assert parse_notification(json.dumps(_envelope(row, version="2.0"))).has_model


def _amazon_example_at(notification_type: str, version: str) -> dict[str, Any]:
    """Amazon's first example of a notification type, with its payload version set to ``version``."""
    (row,) = [row for row in NOTIFICATIONS if row.notification_type == notification_type]
    example: dict[str, Any] = json.loads(_file_of(row).read_text(encoding="utf-8"))["examples"][0]
    key = "PayloadVersion" if "PayloadVersion" in example else "payloadVersion"
    assert example[key] == "2020-09-04"
    return {**example, key: version}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("notification_type", ["FEED_PROCESSING_FINISHED", "REPORT_PROCESSING_FINISHED"])
def test_a_processing_finished_notification_at_the_documented_version_1_0_reads_into_the_2020_09_04_model(notification_type: str) -> None:
    at_schema = parse_notification(json.dumps(_amazon_example_at(notification_type, "2020-09-04")))
    at_docs = parse_notification(json.dumps(_amazon_example_at(notification_type, "1.0")))
    elsewhere = parse_notification(json.dumps(_amazon_example_at(notification_type, "9.9")))

    assert (at_schema.has_model, at_docs.has_model, elsewhere.has_model) == (True, True, False)
    assert type(at_docs.document) is type(at_schema.document)
    assert at_docs.envelope.payload_version == "1.0"
    assert elsewhere.envelope.payload == at_docs.envelope.payload


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("not json", "not valid JSON"),
        ("[1, 2]", "a JSON value that is not an object"),
        ('{"Payload": {}}', "not an SP-API notification envelope: NotificationType"),
        ('{"NotificationType": 7}', "not an SP-API notification envelope"),
        (
            '{"version": "0", "id": "e-1", "detail-type": "ANY_OFFER_CHANGED", "source": "aws.partner/sellingpartnerapi.amazon.com", "detail": {}}',
            "EventBridge event",
        ),
    ],
)
def test_a_body_that_is_no_notification_envelope_is_refused(body: str, reason: str) -> None:
    with pytest.raises(DocumentError, match=reason):
        parse_notification(body)


@pytest.mark.os_agnostic
def test_a_known_notification_that_does_not_fit_its_model_is_refused_naming_the_field_but_no_value() -> None:
    (row,) = [row for row in NOTIFICATIONS if row.notification_type == "ORDER_CHANGE"]
    body = _envelope(row, payload={"OrderChangeNotification": {"SellerId": "A1", "Summary": {"NumberOfItemsShipped": "SECRET-TEXT"}}})

    with pytest.raises(DocumentError, match=r"the ORDER_CHANGE notification does not fit its model OrderChangeNotification: ") as caught:
        parse_notification(json.dumps(body))

    assert "SECRET-TEXT" not in str(caught.value)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


@pytest.mark.os_agnostic
def test_amazon_spells_15_notification_envelopes_in_pascal_case_and_11_in_camel_case() -> None:
    assert sum(_pascal(row) for row in NOTIFICATIONS) == 15
    assert len(NOTIFICATIONS) == 26


@pytest.mark.os_agnostic
def test_both_envelope_spellings_fill_one_envelope_model() -> None:
    camel = NotificationEnvelope.model_validate({"notificationType": "X", "payloadVersion": "1", "notificationMetadata": {"notificationId": "n"}})
    pascal = NotificationEnvelope.model_validate({"NotificationType": "X", "PayloadVersion": "1", "NotificationMetadata": {"NotificationId": "n"}})

    assert camel == pascal


def _example_feed() -> ListingsFeed:
    return ListingsFeed.model_validate_json((SPEC / "feeds" / "listings-feed-schema-v2.example.json").read_bytes())


@pytest.mark.os_agnostic
def test_the_example_feed_is_written_header_first_then_one_piece_per_message_and_reads_back_as_itself() -> None:
    feed = _example_feed()

    pieces = list(listings_feed_json(feed.header, messages=feed.messages))

    assert len(pieces) == len(feed.messages) + 2
    assert pieces[0].startswith(b'{"header":{"sellerId":')
    assert ListingsFeed.model_validate_json(b"".join(pieces)) == feed
    assert json.loads(b"".join(pieces)) == json.loads(feed.model_dump_json(exclude_none=True))
    assert LISTINGS_FEED_CONTENT_TYPE == "application/json; charset=UTF-8"


@pytest.mark.os_agnostic
def test_messages_of_the_single_message_schema_and_mappings_are_written_as_feed_messages() -> None:
    messages: list[object] = [
        ListingsFeedMessageDelete(message_id=1, sku="SKU-1"),
        {"messageId": 2, "sku": "SKU-2", "operationType": "DELETE"},
        MessagesDelete(message_id=3, sku="SKU-3"),
    ]

    written = json.loads(b"".join(listings_feed_json({"sellerId": "A1EXAMPLE"}, messages=messages)))

    assert written == {
        "header": {"sellerId": "A1EXAMPLE", "version": "2.0"},
        "messages": [{"messageId": number, "sku": f"SKU-{number}", "operationType": "DELETE"} for number in (1, 2, 3)],
    }


@pytest.mark.os_agnostic
def test_the_feed_caps_message_id_where_the_single_message_schema_does_not() -> None:
    message = ListingsFeedMessageUpdate(message_id=2**31, sku="SKU-1", product_type="SHIRT", attributes={"a": [1]})

    with pytest.raises(RequestLimitError, match=r"MessagesUpdate.message_id must be at most 2147483647"):
        list(listings_feed_json(Header(seller_id="A1EXAMPLE"), messages=[message]))


@pytest.mark.os_agnostic
def test_a_message_outside_its_limits_or_model_stops_the_feed_before_its_bytes_are_written() -> None:
    good = MessagesDelete(message_id=1, sku="SKU-1")
    written: list[bytes] = []

    with pytest.raises(RequestLimitError, match=r"MessagesUpdate.attributes must hold at least 1 entry \(minProperties 1"):
        written.extend(
            listings_feed_json(Header(seller_id="A1EXAMPLE"), messages=[good, MessagesUpdate(message_id=2, sku="S", product_type="P", attributes={})])
        )
    assert len(written) == 2
    with pytest.raises(ValidationError, match="attributes"):
        list(listings_feed_json(Header(seller_id="A1EXAMPLE"), messages=[{"messageId": 1, "sku": "S", "operationType": "DELETE", "attributes": {"a": [1]}}]))


def _deletes(count: int) -> Iterator[MessagesDelete]:
    for number in range(1, count + 1):
        yield MessagesDelete(message_id=number, sku=f"SKU-{number}")


@pytest.mark.os_agnostic
def test_a_feed_holds_one_to_25000_messages_and_the_25001st_is_refused_before_it_is_written() -> None:
    header = Header(seller_id="A1EXAMPLE")
    written: list[bytes] = []

    assert json.loads(b"".join(listings_feed_json(header, messages=_deletes(25000))))["messages"][-1]["messageId"] == 25000
    with pytest.raises(RequestLimitError, match=r"ListingsFeed.messages must hold at most 25000 items \(maxItems 25000 in the model\)"):
        written.extend(listings_feed_json(header, messages=_deletes(25001)))
    assert len(written) == 25001
    with pytest.raises(RequestLimitError, match=r"ListingsFeed.messages must hold at least 1 item \(minItems 1 in the model\)"):
        list(listings_feed_json(header, messages=[]))


@pytest.mark.os_agnostic
def test_a_header_outside_its_limits_is_refused_before_anything_is_written() -> None:
    header = Header.model_validate({"sellerId": "A1EXAMPLE", "report": {"includedData": [], "apiVersion": "2021-08-01"}})

    with pytest.raises(RequestLimitError, match=r"HeaderReport.included_data must hold at least 1 item"):
        next(listings_feed_json(header, messages=_deletes(1)))
