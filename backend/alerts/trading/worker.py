"""One-second durable management loop; no phone/notification dependency."""

from sqlalchemy import select

from .. import runtime_health
from ..runtime_supervisor import Loop, run_group
from ..storage import bootstrap, transaction
from .management import tick
from .models import Account
from .service import account


def step():
    with transaction() as db:
        ids = list(db.scalars(select(Account.id)))
    for account_id in ids:
        with transaction() as db:
            runtime_health.assert_current(db)
            tick(db, account(db, account_id))


def loop(stop):
    while not stop.is_set():
        step()
        runtime_health.progress()
        stop.wait(1)


def run(*, stop=None, handle_signals=True):
    bootstrap()
    # Account row locks and unique step keys serialize duplicate workers safely.
    reporter = runtime_health.Progress("trading", "trading_management", runtime_health.boot())
    reporter.claim()

    def execute(shared_stop):
        with runtime_health.reporting(reporter):
            loop(shared_stop)

    run_group((Loop("trading_management", execute),), stop=stop, handle_signals=handle_signals,
              on_state=lambda role, state, error: reporter.record(state=state, error=error, completed=False))
