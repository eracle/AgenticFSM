# Let an LLM change a row's status, within limits

A customer writes about their order, and a model could read the message and say what happens
next. The risk is what it might say: a status that doesn't exist, or `shipped` for an order
nobody packed.

With [AgenticFSM](../README.md) the model picks one move out of the ones you list. This guide
uses the machine from the README's [quick start](../README.md#quick-start).

## Say what the model may choose

```python
class MessageRead(Decision):
    reason: str

def message_prompt(order):
    return order.message and f"Where does this message put the order?\n{order.message}"

read_message = Decide(prompt=message_prompt, schema=MessageRead)

class Order(States):
    pending   = InitialState("Placed, not paid yet", handler=await_payment)
    paid      = State("Payment cleared, waiting to ship", handler=read_message)
    support   = State("The customer wrote anything else; a person replies", handler=await_reply)
    shipped   = FinalState("Handed to the carrier")
    cancelled = FinalState("The customer asked to cancel")

EDGES = [
    (Order.pending, Order.paid),
    (Order.paid,    Order.shipped, has_tracking),
    (Order.paid,    Order.cancelled),
    (Order.paid,    Order.support),
    (Order.support, Order.paid),
]
```

- **The choices come from the edges.** In `paid` the model is offered `cancelled` and `support`,
  each with its description. The schema it must fill accepts nothing else.
- **`shipped` has a condition, so the model never sees it.** Only a tracking number leads there.
- **Give it a way out.** Without `support`, a customer who writes "thanks!" could only be
  cancelled. Whatever the model can meet needs a state of its own.
- **No message, no call.** When the prompt function returns nothing, the order stays and no model
  is paid for.

The descriptions are the model's instructions. When it chooses wrongly, rewrite them first.

## Read why it decided

The whole decision is logged with the move:

```python
move = orders.history(42)[-1]
move.decided_by      # 'llm:anthropic:claude-haiku-5-5'
move.decision        # {'to': 'cancelled', 'reason': 'They asked to cancel'}
```

Add a field to the schema for anything else you want kept, such as a confidence or a quote from
the message.

## Let a person or a coding agent answer

Anyone can decide in the model's place, with no API key. They read what the model would have
been given, then answer:

```python
brief = orders.brief(42)
brief.prompt         # the message, as the model would read it
brief.choices        # [('cancelled', 'The customer asked to cancel'), ('support', ...)]

orders.fire(42, answer={"to": "support", "reason": "They ask about the size"})
```

From a shell, which is how a coding agent such as Claude Code would do it:

```bash
export AGENTIC_FSM_MACHINE=shop.lifecycle:orders
agfsm fire order:42 --agent
agfsm fire order:42 --answer '{"to": "support", "reason": "They ask about the size"}'
```

An answer is held to the same rules as the model: one that isn't among the choices, or lacks a
field, is refused and writes nothing. The move is logged with `decided_by` as `agent`.

## Ask a person to approve what the model chose

Make the approval a state. The model moves the order to `cancel_proposed`, and a fact that a
person records moves it on:

```python
cancel_proposed = State("The customer seems to want to cancel; a person confirms", handler=await_approval)

@check
def await_approval(order):
    if order.cancel_approved is None:
        return None                       # nobody has looked yet
    return Order.cancelled if order.cancel_approved else Order.support
```

Nothing is paused in memory while the person thinks. The order sits in `cancel_proposed` for as
long as it takes, and `orders.in_state(Order.cancel_proposed)` is the list to go through.

## Use tools, or another model

Pass a [Pydantic AI](https://ai.pydantic.dev) `Agent` as `agent=` in place of `schema=`, with
its own model, tools and instructions. See
[Letting a model decide](../README.md#letting-a-model-decide).

## Test it without calling a model

Give the machine the in-memory backend and an answer:

```python
def test_a_cancellation_ends_the_order():
    orders.start(42)
    orders.fire(42)                                               # pending -> paid
    orders.fire(42, answer={"to": "cancelled", "reason": "test"})
    assert orders.state_of(42) == Order.cancelled
```

This tests your machine. Whether the model reads messages well is a separate question: try it on
past messages whose right answer you know.
