"""Enums print as their wire value, serialise to it, and stay open in answers.

Every enum the library declares, generated or hand-written, is a ``StrEnum``: ``str()``, an
f-string and ``format()`` give the value Amazon sends and expects, never ``Class.MEMBER``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from lib_amazon_api.apis.feeds_2021_06_30.models import Feed, FeedProcessingStatus
from lib_amazon_api.apis.shipping_v2.models import LiquidVolume, LiquidVolumeUnit
from lib_amazon_api.domain.credentials import GrantlessScope
from lib_amazon_api.domain.marketplaces import Region
from lib_amazon_api.domain.rate_limit import RateSource
from lib_amazon_api.domain.restricted import DataElement

if TYPE_CHECKING:
    from enum import Enum

_MEMBERS: list[Enum] = [
    FeedProcessingStatus.IN_QUEUE,
    LiquidVolumeUnit.FL_OZ,
    GrantlessScope.NOTIFICATIONS,
    Region.EU,
    RateSource.OVERRIDE,
    DataElement.BUYER_INFO,
]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("member", _MEMBERS, ids=lambda member: type(member).__name__)
def test_a_member_prints_as_its_wire_value(member: Enum) -> None:
    assert (str(member), f"{member}", format(member)) == (member.value, member.value, member.value)


@pytest.mark.os_agnostic
def test_a_request_model_holding_an_enum_serialises_to_the_value() -> None:
    volume = LiquidVolume(unit=LiquidVolumeUnit.FL_OZ, value=1.5)

    assert volume.model_dump_json() == '{"unit":"FL_OZ","value":1.5}'


@pytest.mark.os_agnostic
def test_an_answer_keeps_a_known_value_as_the_member_and_an_unknown_one_as_text() -> None:
    known = Feed.model_validate({"processingStatus": "DONE"})
    unknown = Feed.model_validate({"processingStatus": "PAUSED_BY_AMAZON"})

    assert known.processing_status is FeedProcessingStatus.DONE
    assert type(unknown.processing_status) is str
    assert unknown.processing_status == "PAUSED_BY_AMAZON"
    assert '"processingStatus":"DONE"' in known.model_dump_json(by_alias=True)
    assert '"processingStatus":"PAUSED_BY_AMAZON"' in unknown.model_dump_json(by_alias=True)
