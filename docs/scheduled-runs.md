# Run a state machine from cron, Celery or Dagster

[AgenticFSM](../README.md) has no scheduler and no worker process. You call it from the one you
have, and each run does the same two things:

```python
# shop/jobs.py
from shop.lifecycle import orders
from shop.models import Order as OrderRow


def move_orders():
    orders.start_all(OrderRow.objects.values_list("pk", flat=True))   # rows added since last time
    return orders.progress_all()                                      # one move each, at most
```

`start_all` skips the orders already started. `progress_all` tries every unfinished order once,
so an order with two moves ahead of it makes the second on the next run.

## cron

With Django, wrap `move_orders` in a management command:

```python
# shop/management/commands/move_orders.py
from django.core.management.base import BaseCommand
from shop.jobs import move_orders


class Command(BaseCommand):
    help = "Move every order that can move."

    def handle(self, **options):
        for move in move_orders():
            self.stdout.write(f"{move.entity}: {move.from_state} -> {move.to_state}")
```

```
* * * * * cd /srv/shop && .venv/bin/python manage.py move_orders
```

Without code of your own, `agfsm progress_all` makes the moves. It has no command for
`start_all`, so your program starts each entity when it creates it.

## Celery

```python
from celery import shared_task
from shop.jobs import move_orders


@shared_task
def move_orders_task():
    move_orders()
```

```python
app.conf.beat_schedule = {
    "move-orders": {"task": "shop.tasks.move_orders_task", "schedule": 60.0},
}
```

If a run takes longer than a minute, the next one overlaps it. On Postgres that is safe: each
order is locked while it is moved, and the second run waits, then sees the new state.

## Dagster

An asset makes the moves, and a sensor starts it only when something is due:

```python
import dagster as dg
from shop.jobs import move_orders
from shop.lifecycle import orders


@dg.asset
def order_lifecycle(context: dg.AssetExecutionContext):
    for move in move_orders():
        context.log.info(f"{move.entity}: {move.from_state} -> {move.to_state}")


@dg.sensor(target=order_lifecycle, minimum_interval_seconds=60)
def orders_due():
    if orders.due():
        yield dg.RunRequest()
```

`due()` writes nothing. It runs the conditions and the handlers marked `@check`, which only read.
Any other handler can't be tried without its effect, so its entities always count as due: mark
every handler that only reads. `due()` also sees only orders already started, so start new ones
where they are created, or in the sensor.

Outside a Django project, use the
[SQLAlchemy backend](../README.md#sqlalchemy).

## When a handler raises

That order's move is undone and the others are still tried. Then `ProgressError` is raised, so
the job shows as failed:

```python
from agentic_fsm import ProgressError

try:
    moves = orders.progress_all()
except ProgressError as error:
    error.moves       # what moved
    error.failures    # {'42': ConnectionError(...)}
    raise
```

The failed order stays in its state and is tried again on the next run.

## Handlers with an effect

A handler that sends an email can be run twice: if the process dies after sending and before the
move is committed, the next run starts it again. Where the service takes an idempotency key,
pass one, such as `order-42-shipped`, and the second send does nothing.

## One worker per kind of work

A slow model call shouldn't hold up the warehouse. Tag the states, and give each job its own tag:

```python
pending = InitialState("Placed, not paid yet", handler=await_payment, tags={"facts"})
paid    = State("Payment cleared, waiting to ship", handler=read_message, tags={"model"})
```

```python
orders.progress_all("facts")              # every minute
orders.progress_all("model", limit=20)    # every ten minutes, at most 20 moves
```

## Waiting for days

There are no timers. A handler that waits compares a time you stored with now:

```python
@check
def await_payment(order):
    if order.paid_at:
        return Order.paid
    if timezone.now() - order.created_at > timedelta(days=7):
        return Order.expired
    return None
```

The order moves on the first run after the seventh day.
