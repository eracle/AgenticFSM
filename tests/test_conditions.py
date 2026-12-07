"""An edge with a condition is taken when the condition holds, before the state's handler, and is
never offered to the handler or to a model."""

import pytest
from pydantic_ai import models
from pydantic_ai.models.test import TestModel

from agentic_fsm import (
    Decide,
    Decision,
    FinalState,
    Handler,
    InitialState,
    Machine,
    MachineError,
    State,
    States,
    TransitionError,
)
from agentic_fsm.cli import _graph_text, mermaid

from .conftest import new_order

models.ALLOW_MODEL_REQUESTS = False


class Refund(Decision):
    amount: int


class Expired(Handler):
    """A condition that is a ``Handler``: who decided and what goes with the move are its own."""

    reads_only = True
    decided_by = "clock"

    def run(self, order, targets):
        return order.expired

    def effect(self, order, result):
        order.told.append(result)


def cancelled(order):
    return order.cancel_requested


def refunded(order):
    return Refund(to=Order.refunded, amount=order.refund) if order.refund else None


def arrived(order):
    return order.delivered


review = Decide(prompt=lambda order: "Is it fraud?")


class Order(States):
    review = InitialState("Placed, flagged for a look", handler=review)
    shipped = State("Handed to the carrier")
    delivered = FinalState("The carrier delivered it")
    rejected = FinalState("It is fraud")
    cancelled = FinalState("Cancelled before it shipped")
    refunded = FinalState("Money returned")


EDGES = [
    (Order.review, Order.cancelled, cancelled),
    ((Order.review, Order.shipped), Order.refunded, refunded),
    (Order.review, Order.rejected, Expired()),
    (Order.review, Order.shipped),
    (Order.review, Order.rejected),
    (Order.shipped, Order.delivered, arrived),
]


def an_order(**facts):
    return new_order(**{"refund": 0, "expired": False, "told": [], **facts})


def order_machine(backend, table):
    return Machine(Order, EDGES, load=lambda order_id: table[order_id], backend=backend)


@pytest.fixture
def orders(backend, table):
    table["1"] = an_order()
    machine = order_machine(backend, table)
    machine.start(1)
    return machine


def deciding(**fields):
    return review.agent.override(model=TestModel(custom_output_args=fields))


# ── Which one moves the entity ──


def test_a_condition_that_holds_moves_the_entity_and_no_model_is_asked(orders, table):
    table["1"].cancel_requested = True
    move = orders.fire(1)
    assert (move.to_state, move.decided_by, move.decision) == ("cancelled", "code", None)


def test_the_first_condition_in_the_list_wins(orders, table):
    table["1"].cancel_requested, table["1"].refund = True, 5
    assert orders.fire(1).to_state == "cancelled"


def test_the_handler_runs_when_no_condition_holds(orders):
    with deciding(to="shipped"):
        assert orders.fire(1).to_state == "shipped"


def test_a_decision_is_logged_whole(orders, table):
    table["1"].refund = 5
    assert orders.fire(1).decision == {"to": "refunded", "amount": 5}


def test_a_handler_as_a_condition_says_who_decided_and_runs_its_effect(orders, table):
    table["1"].expired = True
    move = orders.fire(1)
    assert (move.to_state, move.decided_by) == ("rejected", "clock")
    assert table["1"].told == [Order.rejected]


def test_an_effect_that_raises_writes_no_move(orders, table):
    table["1"].expired, table["1"].told = True, None
    with pytest.raises(AttributeError):
        orders.fire(1)
    assert orders.state_of(1) == Order.review


# ── What a handler and a model are offered ──


def test_a_model_is_never_offered_a_state_only_a_condition_leads_to(orders):
    assert [value for value, _ in orders.brief(1).choices] == ["shipped", "rejected"]
    with pytest.raises(TransitionError, match="doesn't validate"):
        orders.fire(1, answer="cancelled")
    assert orders.state_of(1) == Order.review


def test_an_answer_is_refused_once_a_condition_holds(orders, table):
    table["1"].cancel_requested = True
    with pytest.raises(TransitionError, match="to cancelled itself"):
        orders.fire(1, answer="shipped")
    with pytest.raises(TransitionError, match="to cancelled itself"):
        orders.brief(1)


# ── A state with no handler ──


def test_a_state_left_only_on_conditions_rests_until_one_holds(orders, table):
    orders.fire(1, answer="shipped")
    assert orders.fire(1) is None
    assert orders.due() == []
    with pytest.raises(TransitionError, match="not now"):
        orders.brief(1)

    table["1"].delivered = True
    assert orders.due() == ["1"]
    assert [move.to_state for move in orders.progress(1)] == ["delivered"]


def test_due_moves_nothing_and_runs_no_effect(orders, table):
    table["1"].expired = True
    assert orders.due() == ["1"]
    assert table["1"].told == []
    assert orders.state_of(1) == Order.review


# ── A condition with a bug ──


@pytest.mark.parametrize("found", ["yes", Order.delivered, Refund(to=Order.refunded, amount=1)])
def test_a_condition_that_returns_anything_else_raises_and_writes_nothing(orders, table, found):
    orders.fire(1, answer="shipped")
    table["1"].delivered = found
    with pytest.raises(TransitionError, match="the condition arrived of shipped -> delivered returned"):
        orders.fire(1)
    assert orders.state_of(1) == Order.shipped


# ── The declaration ──


def build(edges, states=Order):
    return Machine(states, edges, load=lambda order_id: None, backend="agentic_fsm.backends.locmem")


@pytest.mark.parametrize("when", [None, "paid", Order])
def test_refuses_a_condition_that_is_not_a_function_or_a_handler(when):
    with pytest.raises(MachineError, match="edge 6: its condition is"):
        build([*EDGES, (Order.review, Order.delivered, when)])


def test_refuses_a_handler_that_does_not_only_read_as_a_condition():
    with pytest.raises(MachineError, match="edge 6: the condition Decide doesn't only read"):
        build([*EDGES, (Order.review, Order.delivered, review)])


def test_refuses_a_state_with_no_handler_and_an_edge_without_a_condition():
    with pytest.raises(MachineError, match="shipped has no handler"):
        build([*EDGES, (Order.shipped, Order.rejected)])


def test_refuses_a_handler_with_no_edge_to_take():
    class Parcel(States):
        sent = InitialState("On its way", handler=lambda parcel: None)
        lost = FinalState("Never arrived")

    with pytest.raises(MachineError, match="sent has a handler, but every edge leaving it has a condition"):
        build([(Parcel.sent, Parcel.lost, arrived)], Parcel)


def test_the_graph_keeps_pairs_with_each_condition_beside_them():
    graph = build(EDGES).graph()
    assert list(zip(graph.edges, graph.conditions, strict=True)) == [
        (("review", "cancelled"), "cancelled"),
        (("review", "refunded"), "refunded"),
        (("shipped", "refunded"), "refunded"),
        (("review", "rejected"), "Expired"),
        (("review", "shipped"), None),
        (("review", "rejected"), None),
        (("shipped", "delivered"), "arrived"),
    ]
    assert {state.value: state.handler for state in graph.states}["shipped"] is None


def test_show_names_each_condition():
    graph = build(EDGES).graph()
    assert ["shipped", "delivered", "arrived"] in [line.split() for line in _graph_text(graph).splitlines()]
    assert "    shipped --> delivered : arrived" in mermaid(graph).splitlines()
    assert "    review --> shipped" in mermaid(graph).splitlines()
