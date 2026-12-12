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
        with transaction() as db:
            runtime_health.assert_current(db)
            ids = list(db.scalars(select(Account.id).where(
                Account.identity["environment"].as_string().in_(["demo", "live"]))))
        errors, ends = {}, {}
        for ident in ids or [None]:
            try:
                with transaction() as db:
                    runtime_health.assert_current(db)
                    result = publish_all(db, ident)
                if ident is not None:
                    ends[ident] = result
            except runtime_health.RuntimeOwnershipLost:
                raise
            except Exception as error:
                errors[ident or "discovery"] = type(error).__name__
                logging.getLogger(__name__).warning("mt4_continuation_failed type=%s", type(error).__name__)
        runtime_health.progress(state="failed" if errors else "idle",
                                error=next(iter(errors.values()), None),
                                watermark={"confirmed_end": ends, "errors": errors})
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
    boot = runtime_health.boot()
    reporters = {r: runtime_health.Progress("trading", r, boot) for r in runtime_health.TRADING_ROLES}
    with transaction() as db:
        for reporter in reporters.values():
            reporter.claim(db)

    def execute(shared_stop):
        with runtime_health.reporting(reporters["trading_management"]):
            loop(shared_stop)

    def quotes(shared_stop):
        with runtime_health.reporting(reporters["mt4_continuation"]):
            quote_loop(shared_stop)

    run_group((Loop("trading_management", execute), Loop("mt4_continuation", quotes)), stop=stop, handle_signals=handle_signals,
              on_state=lambda role, state, error: reporters[role].record(state=state, error=error, completed=False))
