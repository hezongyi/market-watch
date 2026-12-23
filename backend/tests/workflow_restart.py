"""Resume the isolated A20 management loop in a new interpreter, without an API client."""
import json
import sys
from pathlib import Path

from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, management, market_basis, scale_engine, schemas
from alerts.trading import models as m
from alerts.trading.workflow_actions import check_execution_format
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from adapters.mt4.agent.mock import MockTerminal


def replay_quote(db, acct, *args, **kwargs):
    return acct.snapshot["quotes"]["EURUSD"]


if __name__ == "__main__":
    path, account_id, mode = sys.argv[1:]
    market_basis.reference_quote = scale_engine.market = replay_quote
    with Session(create_engine("sqlite:///" + path)) as db, db.begin():
        check_execution_format(db)
        acct = db.get(m.Account, account_id)
        assert acct.identity["environment"] == "demo"
        # Simulate the bridge lease expiring during the restart, then reconnect.
        acct.observed_at = now_ms() - 21_000
        generation = bridge.connect(db, acct, "capture")
        assert generation == 2
        unknown = db.query(m.Command).filter_by(account_id=account_id, state="unknown").one_or_none()
        assert (unknown is not None) == (mode == "lost")
        if unknown:
            assert unknown.payload["action"] == "close"
            assert bridge.dispatch(db, acct, generation) is None
            terminal = MockTerminal(Path(path).with_name("workflow.db"), acct.snapshot)
            try:
                receipt = schemas.Receipt.model_validate(terminal.query(unknown.id))
            finally:
                terminal.close()
            try:
                bridge.receipt(db, acct, generation - 1, receipt)
            except CapabilityError as error:
                assert error.code == "STALE_EXECUTOR"
            else:
                raise AssertionError("superseded bridge must not confirm a close")
            assert unknown.state == "unknown"
            bridge.receipt(db, acct, generation, receipt)
            bridge.receipt(db, acct, generation, receipt)
            assert unknown.state == "succeeded"
        snapshot = json.loads(Path(path).with_suffix(".json").read_text())
        snapshot.update(captured_at=now_ms(), sequence=1)
        snapshot["quotes"] = acct.snapshot["quotes"]
        snapshot["quotes"]["EURUSD"]["observed_at"] = now_ms()
        bridge.sync(db, acct, generation, schemas.Snapshot.model_validate(snapshot))
        management.tick(db, acct)
        management.tick(db, acct)
        pending = db.query(m.Command).filter_by(account_id=account_id, state="accepted").all()
        assert [cmd.payload["action"] for cmd in pending] == ["close"]
