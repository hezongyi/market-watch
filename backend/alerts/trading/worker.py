"""One-second durable management loop; no phone/notification dependency."""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from time import monotonic

from sqlalchemy import select

from .. import runtime_health
from ..runtime_supervisor import Loop, run_group
from ..storage import bootstrap, now_ms, transaction
from .equity import HOUR, record_hour
from .management import tick
from .models import Account
from .service import account
from .workflow_actions import WORKFLOW_FORMAT


def active_accounts():
    with transaction() as db:
        return list(
            db.scalars(
                select(Account.id).where(Account.identity["environment"].as_string() != "archived")
            )
        )


def evaluate(account_id, sample_offline):
    with transaction() as db:
        started = monotonic()
        acct = account(db, account_id)
        lock_ms = int((monotonic() - started) * 1000)
        tick(db, acct)
        if sample_offline:
            record_hour(db, acct, now_ms())
        # Only fence commit. A slow account must not own the global heartbeat
        # lock during evaluation. All broker actions are transactional intents.
        db.flush()
        from sqlalchemy import func

        from .models import Command
        backlog, oldest = db.execute(select(func.count(), func.min(Command.updated_at)).where(
            Command.account_id == account_id, Command.state.in_(("accepted","dispatched","executing","unknown"))
        )).one()
        runtime_health.assert_current(db)
        return dict(lock_ms=lock_ms, backlog=backlog,
                    oldest_ms=max(0, now_ms()-oldest) if oldest else None,
                    input_age_ms=max(0, now_ms()-acct.observed_at) if acct.observed_at else None)


def step(*, sample_offline=False):
    for ident in active_accounts():
        evaluate(ident, sample_offline)


def _sqlstate(error):
    orig = getattr(error, "orig", None)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def _publish_quotes(ident):
    from sqlalchemy.exc import OperationalError

    from ..mt4_continuation import publish_all

    # Retry only an explicitly aborted quote transaction, never trading commands.
    for attempt in range(2):
        try:
            with transaction() as db:
                runtime_health.assert_current(db)
                return publish_all(db, ident)
        except OperationalError as error:
            code = _sqlstate(error)
            if attempt or code not in {"40P01", "40001"}:
                raise
            logging.getLogger(__name__).warning("mt4_continuation_retry sqlstate=%s", code)


def _inspect_capacity():
    from ..terminal_capacity import candidates, inspect_stream

    with transaction() as db:
        runtime_health.assert_current(db)
        streams = candidates(db)
    failures = 0
    for stream in streams:
        try:
            with transaction() as db:
                runtime_health.assert_current(db)
                if db.get_bind().dialect.name == "postgresql":
                    from sqlalchemy import text
                    db.execute(text("SET LOCAL lock_timeout = '200ms'"))
                    db.execute(text("SET LOCAL statement_timeout = '1s'"))
                inspect_stream(db, stream, now_ms())
        except runtime_health.RuntimeOwnershipLost:
            raise
        except Exception as error:
            failures += 1
            logging.getLogger(__name__).warning("mt4_capacity_stream_failed type=%s", type(error).__name__)
    if failures:
        raise RuntimeError("MT4 capacity inspection incomplete")


def quote_loop(stop):
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mt4-capacity") as pool:
        _quote_loop(stop, pool)


def _quote_loop(stop, pool):
    next_inspection = last_inspected = 0
    inspection = None
    inspection_error = None
    while not stop.is_set():
        with transaction() as db:
            runtime_health.assert_current(db)
            ids = list(
                db.scalars(
                    select(Account.id).where(
                        Account.identity["environment"].as_string().in_(["demo", "live"])
                    )
                )
            )
        errors, ends = {}, {}
        for ident in ids or [None]:
            try:
                result = _publish_quotes(ident)
                if ident is not None:
                    ends[ident] = result
            except runtime_health.RuntimeOwnershipLost:
                raise
            except Exception as error:
                errors[ident or "discovery"] = type(error).__name__
                logging.getLogger(__name__).warning(
                    "mt4_continuation_failed type=%s sqlstate=%s", type(error).__name__, _sqlstate(error)
                )
        if inspection and inspection.done():
            try:
                inspection.result()
                last_inspected = now_ms()
                inspection_error = None
            except runtime_health.RuntimeOwnershipLost:
                raise
            except Exception as error:
                inspection_error = type(error).__name__
                logging.getLogger(__name__).warning("mt4_capacity_inspection_failed type=%s", inspection_error)
            inspection = None
        if not inspection and monotonic() >= next_inspection:
            next_inspection = monotonic() + 60
            inspection = pool.submit(copy_context().run, _inspect_capacity)
        # Housekeeping failure must not declare a fresh quote stream offline.
        runtime_health.progress(
            state="failed" if errors else "idle",
            error=next(iter(errors.values()), None),
            watermark={"confirmed_end": ends, "errors": errors,
                       "capacity_checked_at": last_inspected, "capacity_error": inspection_error},
        )
        stop.wait(1)


def loop(stop, compute_wake=None):
    from .quality_repair import pump

    repair, repair_due = None, 0
    tasks, sampled, errors, due = {}, {}, {}, {}
    elapsed, last_ok, failures, metrics = {}, {}, {}, {}
    from ..publication_wakeup import OMS_CHANNEL, PublicationWakeup

    with (
        PublicationWakeup(channel=OMS_CHANNEL) as wake,
        ThreadPoolExecutor(max_workers=4, thread_name_prefix="oms") as pool,
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="oms-recheck") as repairs,
    ):
        while not stop.is_set():
            hour = now_ms() // HOUR
            for ident, (future, period, started) in list(tasks.items()):
                elapsed[ident] = int((monotonic() - started) * 1000)
                if not future.done():
                    if elapsed[ident] >= 15000:
                        errors[ident] = "AccountEvaluationStalled"
                    continue
                del tasks[ident]
                try:
                    metrics[ident] = future.result()
                    sampled[ident] = period
                    failures.pop(ident, None)
                    last_ok[ident] = now_ms()
                    errors.pop(ident, None)
                except runtime_health.RuntimeOwnershipLost:
                    raise
                except Exception as exc:
                    errors[ident] = type(exc).__name__
                    failures[ident] = min(3, failures.get(ident, 0) + 1)
                    due[ident] = monotonic() + 2 ** (failures[ident] - 1)
                    logging.getLogger(__name__).warning(
                        "oms_evaluation_failed type=%s", errors[ident]
                    )
            now = monotonic()
            if now >= repair_due and (repair is None or repair.done()):
                repair_due = now + 15
                repair = repairs.submit(copy_context().run, pump)
            if not due or min(due.values()) <= now:
                wake.prepare()
                ids = active_accounts()
                due = {ident: due.get(ident, 0) for ident in ids}
                for ident in ids:
                    if due[ident] <= now:
                        due[ident] = now + 1
                        if ident not in tasks:
                            tasks[ident] = (
                                pool.submit(
                                    copy_context().run, evaluate, ident, sampled.get(ident) != hour
                                ),
                                hour,
                                now,
                            )
                errors = {k: v for k, v in errors.items() if k in due}
                runtime_health.progress(
                    state="failed" if errors else "idle",
                    error=next(iter(errors.values()), None),
                    watermark={
                        "workflow": WORKFLOW_FORMAT,
                        "elapsed_ms": dict(elapsed),
                        "accounts": {i: metrics[i] for i in due if i in metrics},
                        "last_ok": dict(last_ok),
                        "errors": errors,
                        "healthy": [i for i in sampled if i in due and i not in errors],
                    },
                )
            if wake.wait(0.2 if due else 1, stop) == "notification":
                if compute_wake is not None:
                    compute_wake.set()
                stop.wait(0.05)
                targets = wake.drain_targets() if hasattr(wake, "drain_targets") else None
                for ident in due:
                    if targets and "" not in targets and ident not in targets:
                        continue
                    if ident not in errors:
                        due[ident] = 0


def run(*, stop=None, handle_signals=True):
    bootstrap()
    # Account row locks and unique step keys serialize duplicate workers safely.
    boot = runtime_health.boot()
    reporters = {
        r: runtime_health.Progress("trading", r, boot) for r in runtime_health.TRADING_ROLES
    }
    from .workflow_actions import check_execution_format
    with transaction() as db:
        check_execution_format(db)
        for reporter in reporters.values():
            reporter.claim(db)

    from threading import Event, Thread

    from .session_exceptions import run as refresh_sessions
    compute_wake = Event()

    def execute(shared_stop):
        with runtime_health.reporting(reporters["trading_management"]):
            if "oms_compute" in reporters:
                loop(shared_stop, compute_wake)
            else:
                loop(shared_stop)

    def quotes(shared_stop):
        Thread(target=refresh_sessions, args=(shared_stop,), daemon=True, name="oms-holidays").start()
        with runtime_health.reporting(reporters["mt4_continuation"]):
            quote_loop(shared_stop)

    def compute(shared_stop):
        from .market_compute import run as compute_loop
        with runtime_health.reporting(reporters["oms_compute"]):
            compute_loop(shared_stop, compute_wake)

    loops = (Loop("trading_management", execute), Loop("mt4_continuation", quotes))
    if "oms_compute" in reporters:
        loops += (Loop("oms_compute", compute),)
    run_group(
        loops,
        stop=stop,
        handle_signals=handle_signals,
        on_state=lambda role, state, error: reporters[role].record(
            state=state, error=error, completed=False
        ),
    )
