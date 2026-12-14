"""The whole-call budget: what the next exchange may take, and when nothing is left."""

from __future__ import annotations

import pytest
from sp_api_fakes import FakeClock

from lib_amazon_api.adapters.call_budget import CallBudget
from lib_amazon_api.domain import CallTimeoutError


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("spent", "own", "deadline"), [(0.0, 30.0, 10.0), (4.0, 30.0, 6.0), (4.0, 2.0, 2.0)])
def test_the_next_exchange_gets_its_own_deadline_or_what_is_left(spent: float, own: float, deadline: float) -> None:
    clock = FakeClock()
    budget = CallBudget.starting(clock, operation="getOrder", seconds=10.0)
    clock.advance(spent)

    assert budget.exchange_timeout(own, operation="lwa-token") == deadline


@pytest.mark.os_agnostic
@pytest.mark.parametrize("spent", [10.0, 12.5])
@pytest.mark.parametrize("step", ["exchange_timeout", "ensure_left"])
def test_a_spent_budget_refuses_the_next_exchange(spent: float, step: str) -> None:
    clock = FakeClock()
    budget = CallBudget.starting(clock, operation="getOrder", seconds=10.0)
    clock.advance(spent)

    with pytest.raises(CallTimeoutError, match=r"^lwa-token stopped within its call budget of 10 seconds: the next exchange would overrun it$"):
        if step == "exchange_timeout":
            budget.exchange_timeout(30.0, operation="lwa-token")
        else:
            budget.ensure_left(operation="lwa-token")
