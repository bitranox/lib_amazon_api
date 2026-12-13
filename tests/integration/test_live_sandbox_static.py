"""Every static sandbox entry of every model, sent through the generated client to the hosted sandbox.

Each entry's request goes to the sandbox host :attr:`sandbox_cases.StaticCase.region` names (the
one host that serves the operation where the sandbox serves it on one host only, else the region
of the entry's marketplace, else NA), through the generated method with the entry's parameter
values (typed as the method declares them; required parameters the entry leaves out are sent with
a filler, see :func:`sandbox_cases.call_plan`). A grantless operation is sent with a token for its
scope. A 2xx entry's answer, decoded by the client and dumped by wire name, must equal the canned
response (JSON nulls and date-time spellings of the same instant aside, as in the unit round-trip
test); an error entry must raise :class:`ApiError` - :class:`AuthenticationError` for a 401 or 403
entry, which the library raises for those - with the entry's status and its ``errors`` list (an
absent ``details`` and an empty one count as the same: the sandbox sends ``"details": ""`` where
the canned errors leave the field out).

Where Amazon's sandbox answers differently from its own model, the case is listed in
:data:`sandbox_known.SANDBOX_DIFFERS` with what it answers instead; such a case is a strict
``xfail``, so it reports when the sandbox starts to agree with the model.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, cast

import pytest
from pydantic_core import to_jsonable_python
from sandbox_cases import StaticCase, call_plan, differences, static_cases, without_nulls
from sandbox_credentials import masked
from sandbox_known import NOT_SENT, SANDBOX_DIFFERS

from lib_amazon_api.domain import GrantlessScope
from lib_amazon_api.domain.errors import ApiError, AuthenticationError, ParameterValueError

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport
    from lib_amazon_api.domain import Region

pytestmark = [pytest.mark.integration, pytest.mark.local_only, pytest.mark.os_agnostic]


def _param(case: StaticCase) -> object:
    marks: list[pytest.MarkDecorator] = []
    reason = SANDBOX_DIFFERS.get(case.case_id)
    if reason is not None:
        marks.append(pytest.mark.xfail(reason=reason, strict=True))
    return pytest.param(case, id=case.case_id, marks=marks)


CASES = static_cases()
_AUTH_STATUSES = frozenset({401, 403})


def _client(case: StaticCase, transport: SpApiTransport) -> object:
    package = importlib.import_module(f"lib_amazon_api.apis.{case.package}")
    name = next(name for name in cast("list[str]", package.__all__) if name.endswith("Client"))
    return cast("Callable[[SpApiTransport], object]", getattr(package, name))(transport)


def _error_list(response: JsonValue) -> list[tuple[object, object, object]]:
    errors = response.get("errors") if isinstance(response, dict) else None
    entries = errors if isinstance(errors, list) else []
    return [(entry.get("code"), entry.get("message"), entry.get("details") or None) for entry in entries if isinstance(entry, dict)]


def _send(method: Callable[..., object], arguments: dict[str, object]) -> object:
    """Call the generated method; an entry its own model's rules refuse before sending is skipped."""
    try:
        return method(**arguments)
    except (TypeError, ParameterValueError) as exc:
        # The request checks (required fields, enum values, path values) run before anything is
        # sent; an entry that breaks them contradicts its own model.
        pytest.skip(f"the client refuses the entry before sending: {exc}")


@pytest.mark.parametrize("case", [_param(case) for case in CASES])
def test_the_sandbox_answers_each_static_entry_as_the_model_says(
    case: StaticCase, sandbox_transports: Callable[[Region, GrantlessScope | None], SpApiTransport]
) -> None:
    if case.case_id in NOT_SENT:
        pytest.skip(NOT_SENT[case.case_id])
    plan = call_plan(case)
    if isinstance(plan, str):
        pytest.skip(f"not sendable through the generated client: {plan}")
    scope = GrantlessScope[case.grantless_scope] if case.grantless_scope else None
    method = cast("Callable[..., object]", getattr(_client(case, sandbox_transports(case.region, scope)), case.operation.method_name))

    if case.status >= 300:
        # The library raises AuthenticationError for a 401 or 403 (after one try with a fresh token).
        expected = (ApiError, AuthenticationError) if case.status in _AUTH_STATUSES else ApiError
        with pytest.raises(expected) as refused:
            _send(method, plan.arguments)
        got = [(error.code, error.message, error.details or None) for error in refused.value.errors]
        assert (refused.value.status, got) == (case.status, _error_list(case.response)), masked(str(refused.value))
        return

    answer: JsonValue = to_jsonable_python(_send(method, plan.arguments), by_alias=True, exclude_none=True)
    if answer is None:
        assert case.response in ({}, "", None)
        return
    assert differences(without_nulls(case.response), answer) == []


#: One entry per area the library is most used for; each must be sent and answered as the model says.
REPRESENTATIVE = frozenset(
    {
        "sellers_v1:getMarketplaceParticipations:200:0",
        "orders_v0:getOrders:200:0",
        "catalog_items_2022_04_01:searchCatalogItems:200:0",
        "listings_items_2021_08_01:searchListingsItems:200:0",
        "listings_items_2021_08_01:getListingsItem:400:0",
        "reports_2021_06_30:createReport:202:1",
        "reports_2021_06_30:getReports:200:0",
        "feeds_2021_06_30:createFeedDocument:201:0",
        "notifications_v1:getSubscriptions:200:0",
    }
)


def test_the_representative_entries_are_sent_and_expected_to_agree() -> None:
    by_id = {case.case_id: case for case in CASES}

    assert REPRESENTATIVE.issubset(by_id)
    assert not REPRESENTATIVE & (set(NOT_SENT) | set(SANDBOX_DIFFERS))
    assert [case_id for case_id in sorted(REPRESENTATIVE) if isinstance(call_plan(by_id[case_id]), str)] == []


def test_every_listed_case_id_names_a_static_entry() -> None:
    ids = {case.case_id for case in CASES}

    assert set(NOT_SENT) <= ids
    assert set(SANDBOX_DIFFERS) <= ids
    assert not set(NOT_SENT) & set(SANDBOX_DIFFERS)
