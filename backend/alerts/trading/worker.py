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
            tick(db, account(db, account_id))


def loop(stop):
    while not stop.is_set():
        step()
        runtime_health.progress()
        stop.wait(1)


def run(*, stop=None, handle_signals=True):
    bootstrap()
    # Account row locks and unique step keys serialize duplicate workers safely.
    run_group((Loop("trading_management", loop),), stop=stop, handle_signals=handle_signals)
