"""Write a ``JSON_LISTINGS_FEED`` document as JSON, piece by piece, checked against its models first.

A listings feed holds a header and up to 25,000 messages. :func:`listings_feed_json` writes the
header once and then each message on its own, so the JSON of the whole feed is never built as one
string; given the messages as an iterator (a generator reading them from a database, say), the
feed is never held as a list either. Each message is validated into the feed's message model and
checked against every limit the schema declares (item counts, lengths, bounds) before its bytes
are written; :meth:`lib_amazon_api.documents.FeedDocuments.upload_listings_feed` uploads them.
"""

from __future__ import annotations

import functools
import typing
from typing import TYPE_CHECKING, NamedTuple

import pydantic_core
from pydantic import TypeAdapter

from ..apis._runtime import Limits, RequestModel, check_request_body
from ..domain.errors import LimitKeyword, RequestLimitError
from ._entries import FeedDocument
from ._registry import FEEDS

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from typing_extensions import TypeForm

__all__ = ["LISTINGS_FEED_CONTENT_TYPE", "LISTINGS_FEED_TYPE", "listings_feed_json"]

#: The feed type the listings feed models describe, as ``createFeed`` names it.
LISTINGS_FEED_TYPE = "JSON_LISTINGS_FEED"
#: The content type a listings feed is created and uploaded with: JSON in UTF-8, as Amazon's
#: upload sample for JSON feeds writes it (``application/json; charset=UTF-8``).
LISTINGS_FEED_CONTENT_TYPE = "application/json; charset=UTF-8"


class _FeedTypes(NamedTuple):
    """The listings feed's header and message types, and the limits of its message list."""

    header: TypeAdapter[object]
    message: TypeAdapter[object]
    messages: Limits


@functools.lru_cache(maxsize=1)
def _feed_types() -> _FeedTypes:
    entry = next(row for row in FEEDS if row.feed_type == LISTINGS_FEED_TYPE and row.document == FeedDocument.FEED)
    # The feed's root is a model class (a test pins it), its messages a list of the message union.
    feed = typing.cast("type[RequestModel]", entry.load())
    fields = feed.model_fields
    header_type = typing.cast("TypeForm[object]", fields["header"].annotation)
    message_type = typing.cast("TypeForm[object]", typing.get_args(fields["messages"].annotation)[0])
    header: TypeAdapter[object] = TypeAdapter(header_type)
    message: TypeAdapter[object] = TypeAdapter(message_type)
    return _FeedTypes(header=header, message=message, messages=feed.limits_in_requests__["messages"])


def _as_model(adapter: TypeAdapter[object], value: object) -> object:
    """Validate ``value`` into the feed's own model: an instance of it as it is, another model by its attributes, or a mapping."""
    return adapter.validate_python(value, from_attributes=True)


def _count_error(keyword: LimitKeyword, bound: int) -> RequestLimitError:
    """The refusal of a message count outside the feed's ``minItems`` / ``maxItems``, worded as every other limit."""
    word = "most" if keyword is LimitKeyword.MAX_ITEMS else "least"
    unit = "item" if bound == 1 else "items"
    return RequestLimitError(
        operation=LISTINGS_FEED_TYPE, field="ListingsFeed.messages", keyword=keyword, bound=bound, requirement=f"hold at {word} {bound} {unit}"
    )


def listings_feed_json(header: object, *, messages: Iterable[object]) -> Iterator[bytes]:
    """Yield a listings feed's JSON: the header, then each message, each checked before it is written.

    For a built ``ListingsFeed`` pass ``feed.header, feed.messages``. A message may be a model of
    the feed (``MessagesUpdate`` ...), of the single-message schema (``ListingsFeedMessageUpdate``
    ...) or a mapping; it is validated into the feed's message model, which also applies the
    feed's own limits (``messageId`` at most 2147483647).

    Args:
        header: The feed's ``Header`` (or a mapping of it).
        messages: The messages, in order; read once.

    Yields:
        The JSON, in UTF-8: the opening and header first, then one piece per message, then the
        closing.

    Raises:
        pydantic.ValidationError: The header or a message does not fit its model (a field missing,
            an unknown field, a value outside its enum, a field a message's operation forbids).
        RequestLimitError: A field is outside its limits, or the feed holds no message or more
            than 25,000; nothing of the offending message is yielded.

    Examples:
        >>> from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import Header, MessagesDelete
        >>> b"".join(listings_feed_json(Header(seller_id="A1EXAMPLE"), messages=[MessagesDelete(message_id=1, sku="SKU-1")]))
        b'{"header":{"sellerId":"A1EXAMPLE","version":"2.0"},"messages":[{"messageId":1,"sku":"SKU-1","operationType":"DELETE"}]}'
    """
    types = _feed_types()
    checked_header = _as_model(types.header, header)
    check_request_body(checked_header, operation=LISTINGS_FEED_TYPE)
    yield b'{"header":' + pydantic_core.to_json(checked_header, by_alias=True, exclude_none=True) + b',"messages":['
    count = 0
    for message in messages:
        if types.messages.max_items is not None and count >= types.messages.max_items:
            raise _count_error(LimitKeyword.MAX_ITEMS, types.messages.max_items)
        checked = _as_model(types.message, message)
        check_request_body(checked, operation=LISTINGS_FEED_TYPE)
        yield (b"," if count else b"") + pydantic_core.to_json(checked, by_alias=True, exclude_none=True)
        count += 1
    if types.messages.min_items is not None and count < types.messages.min_items:
        raise _count_error(LimitKeyword.MIN_ITEMS, types.messages.min_items)
    yield b"]}"
