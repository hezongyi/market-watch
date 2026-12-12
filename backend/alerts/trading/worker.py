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


def quote_loop(stop):
    import logging

    from ..mt4_continuation import publish_all

    while not stop.is_set():
        try:
            with transaction() as db:
                runtime_health.assert_current(db)
                publish_all(db)
        except Exception as error:
            logging.getLogger(__name__).warning("mt4_continuation_failed type=%s", type(error).__name__)
            stop.wait(4)
        stop.wait(1)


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

    def quotes(shared_stop):
        with runtime_health.reporting(reporter):
            quote_loop(shared_stop)

    run_group((Loop("trading_management", execute), Loop("mt4_continuation", quotes)), stop=stop, handle_signals=handle_signals,
              on_state=lambda role, state, error: reporter.record(state=state, error=error, completed=False))
