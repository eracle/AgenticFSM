# Replace a Django status field with a state machine

A `status` column starts as three choices and a view that sets one of them. Then a webhook sets
it too, and a cron job, and the admin. Nothing says which changes are allowed, and when a row is
in the wrong status nothing says who put it there.

This guide moves an `Order.status` field to [AgenticFSM](../README.md). At the end the allowed
moves are one list, every change is a row in a log, and the column is gone.

## 1. Install the Django backend

```bash
pip install "agentic-fsm[django]"
```

```python
# settings.py
INSTALLED_APPS = [..., "agentic_fsm.backends.django"]
```

```bash
python manage.py migrate agentic_fsm
```

It adds two tables: the current state of each entity, and an append-only log of moves. Your own
tables aren't touched.

## 2. Record facts, not a status

A status is a conclusion. Keep what it was concluded from, and let the machine conclude:

| Status | The fact behind it |
|---|---|
| `paid` | `paid_at` |
| `shipped` | `tracking_number` |
| `cancelled` | `cancel_requested_at` |

```python
class Order(models.Model):
    paid_at = models.DateTimeField(null=True)
    tracking_number = models.CharField(max_length=64, blank=True)
    cancel_requested_at = models.DateTimeField(null=True)
```

Add the fields your model lacks, and fill them from the old status in a data migration. The
webhook now writes `paid_at` and nothing else. Views and the admin write facts too.

## 3. Declare the machine

```python
# shop/lifecycle.py
from agentic_fsm import FinalState, InitialState, Machine, State, States, check
from shop.models import Order as OrderRow


@check                                  # it only reads, so due() may run it
def await_payment(order):
    return Order.paid if order.paid_at else None


def cancel_requested(order):
    return order.cancel_requested_at is not None


def has_tracking(order):
    return bool(order.tracking_number)


class Order(States):
    pending   = InitialState("Placed, not paid yet", handler=await_payment)
    paid      = State("Payment cleared, waiting to ship")
    shipped   = FinalState("Handed to the carrier")
    cancelled = FinalState("Cancelled before it shipped")


orders = Machine(
    Order,
    [
        (Order.paid, Order.shipped, has_tracking),
        ((Order.pending, Order.paid), Order.cancelled, cancel_requested),
        (Order.pending, Order.paid),
    ],
    load=lambda order_id: OrderRow.objects.get(pk=order_id),
    backend="agentic_fsm.backends.django",
)
```

Conditions are tried in list order, so an order that already has a tracking number is `shipped`
even if a cancellation was asked for too.

With `DJANGO_SETTINGS_MODULE` set, `agfsm --machine shop.lifecycle:orders show` prints the
machine.

## 4. Carry the existing rows over

Start every order, then move each one until it rests. The machine replays the facts, so each
order arrives at its state by moves you allowed, and its log shows the path:

```python
ids = list(OrderRow.objects.values_list("pk", flat=True))
orders.start_all(ids)
for order_id in ids:
    orders.progress(order_id)
```

If a handler of yours has an effect, such as sending an email, have it check first whether the
effect is already recorded (a `receipt_sent_at`, say). Otherwise this replay sends it again.

The log gives these moves the time of the replay, not the time the order was really paid. That
stays in `paid_at`.

Compare with the old column before you drop it:

```python
for order in OrderRow.objects.all():
    if orders.state_of(order.pk) != order.status:
        print(order.pk, order.status, orders.state_of(order.pk))
```

A difference is either a fact you didn't fill in, or a row that was in the wrong status.

## 5. Move orders from now on

From a job that runs every minute ([cron, Celery or Dagster](scheduled-runs.md)):

```python
orders.start_all(OrderRow.objects.values_list("pk", flat=True))   # new orders
orders.progress_all()
```

To move an order as soon as its fact arrives, call `orders.progress(order.pk)` in the webhook,
after saving `paid_at`. Two callers can't both move one order: the second waits for the first,
then sees the state it left. (SQLite has no row lock, so run one worker there.)

## 6. Query by state

There is no state column on your table, so there is nothing to drift. For a queryset:

```python
OrderRow.objects.filter(pk__in=orders.in_state(Order.paid))
```

On a large table, use a subquery on the current-state table. The entity's id is stored as text:

```python
from django.db.models import CharField, Exists, OuterRef
from django.db.models.functions import Cast
from agentic_fsm.backends.django.models import CurrentState

paid = CurrentState.objects.filter(
    machine="order", state="paid", entity=Cast(OuterRef("pk"), CharField())
)
OrderRow.objects.filter(Exists(paid))
```

And to see how an order got where it is:

```python
for move in orders.history(42):
    print(move.at, move.from_state, "->", move.to_state, move.decided_by)
```

Then drop the `status` column.

## If you use django-fsm

With [django-fsm-2](https://github.com/django-commons/django-fsm-2) you write a method per
transition and call it. Here a handler looks at the row and says where it goes, so
`progress_all()` can move every row that is ready. If you want methods you call yourself, on a
field of the model, stay with django-fsm-2. If you want rows moved by a job, or some moves
[decided by a model](llm-decisions.md), this fits better.
