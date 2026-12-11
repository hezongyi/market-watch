"""One-second durable management loop; no phone/notification dependency."""

from sqlalchemy import select

from .. import runtime_health
from ..runtime_supervisor import Loop, run_group
from ..storage import bootstrap, now_ms, transaction
from .equity import HOUR, record_hour
from .management import tick
from .models import Account
from .service import account


def step(*, sample_offline=False):
    with transaction() as db:
        ids = list(db.scalars(select(Account.id).where(Account.identity["environment"].as_string() != "archived")))
    for account_id in ids:
        with transaction() as db:
            runtime_health.assert_current(db)
            acct = account(db, account_id)
            tick(db, acct)
            if sample_offline:
                record_hour(db, acct, now_ms())


def loop(stop):
    sampled = None
    while not stop.is_set():
        hour = now_ms() // HOUR
        step(sample_offline=hour != sampled)
        sampled = hour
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
