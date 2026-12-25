import json
from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.mt4_continuation import minute_key
from alerts.storage import Preference
from alerts.trading import minute_recovery as recovery
from alerts.trading.btc_feed import save_minutes

from adapters.mt4.agent import minutes

U = 60000
AT = 1700000000000 // U * U
SYMBOL = "EURUSD"


def bar(i):
    return [AT + i * U, "1.1", "1.3", "1.0", "1.2"]


@pytest.fixture
def interrupted(database):
    acct = SimpleNamespace(
        id="a", identity={"environment": "demo"}, snapshot={"broker_online": True}, generation=2
    )
    with database.begin() as db:
        save_minutes(db, acct.id, [bar(-31)], AT - 30 * U, SYMBOL, recover=True)
        db.flush()
        save_minutes(db, acct.id, [bar(i) for i in range(-12, 0)], AT, SYMBOL, recover=True)
    return acct


def answer(frame, rows):
    return recovery.Response(
        **{k: frame[k] for k in ("request_id", "symbol", "generation")}, rows=rows
    )


def test_recovery_across_restart(database, interrupted, tmp_path):
    a = interrupted
    with database.begin() as db:
        f = recovery.issue(db, a, allowed={"a:EURUSD"}, at=AT)
        assert (f["start"], f["end"]) == (AT - 30 * U, AT - 12 * U)
    terminal = SimpleNamespace(root=tmp_path, identity=a.identity)
    minutes.request(terminal, f, 2)
    assert not (tmp_path / "command.tsv").exists()
    rows = [bar(i) for i in range(-30, -12)]
    payload = answer(f, rows).model_dump()
    (tmp_path / "minutes.json").write_text(json.dumps(dict(payload, identity=a.identity)))
    received = minutes.result(terminal, f)
    with database.begin() as db:
        reply = recovery.Response.model_validate(received)
        recovery.receive(db, a, reply, AT)
        db.flush()
        recovery.receive(db, a, reply, AT)
        tail = db.get(Preference, minute_key(a.id, SYMBOL))
        assert tail.value["rows"] == [bar(i) for i in range(-31, 0)]
        assert db.get(Preference, recovery.key(a.id, SYMBOL)).value["state"] == "received"
        assert not recovery.issue(db, a, allowed={"a:EURUSD"}, at=AT + U)


def test_empty_is_unverified(database, interrupted):
    a = interrupted
    for i in range(3):
        with database.begin() as db:
            at = AT + i * U
            f = recovery.issue(db, a, allowed={"a:EURUSD"}, at=at)
            assert f
            recovery.receive(db, a, answer(f, []), at)
    with database.begin() as db:
        assert db.get(Preference, recovery.key(a.id, SYMBOL)).value["state"] == "unverified"
        assert not recovery.issue(db, a, allowed={"a:EURUSD"}, at=AT + 4 * U)


@pytest.mark.parametrize("case", ["old", "live", "late", "outside", "order", "duplicate"])
def test_no_invalid_merge(database, interrupted, case):
    a = interrupted
    with database.begin() as db:
        f = recovery.issue(db, a, allowed={"a:EURUSD"}, at=AT)
        rows = [bar(-30)]
        if case == "old":
            a.generation += 1
        if case == "live":
            a.identity["environment"] = "live"
        if case == "late":
            rows = [bar(-12)]
        if case == "outside":
            rows = [bar(-31)]
        if case == "order":
            rows = [bar(-28), bar(-29)]
        if case == "duplicate":
            rows *= 2
        with pytest.raises(CapabilityError):
            recovery.receive(db, a, answer(f, rows), AT)
        assert len(db.get(Preference, minute_key(a.id, SYMBOL)).value["rows"]) == 13

def test_monday_recovery_skips_uncertain_weekend(database, interrupted):
    monday = 1700438400000
    with database.begin() as db:
        item = db.get(Preference, recovery.key("a", SYMBOL))
        item.value = dict(state="pending", start=monday-2*86400000, through=monday+48*U,
                          attempts=0, next_at=monday)
        db.flush()
        assert not recovery.issue(db, interrupted, monday+60*U, allowed={"b:EURUSD"})
        frame = recovery.issue(db, interrupted, monday+60*U, allowed={"a:EURUSD"})
        assert frame["start"] == monday and frame["end"] == monday+48*U
        assert item.value["unresolved"] == 2880


@pytest.mark.parametrize("filled", [3, 18])
def test_timed_out_page_counts_only_unknown_minutes(database, interrupted, filled):
    with database.begin() as db:
        for i in range(3):
            assert recovery.issue(db, interrupted, AT+i*U, allowed={"a:EURUSD"})
            db.flush()
        save_minutes(db, "a", [bar(i) for i in range(-30, -30+filled)], AT+3*U, SYMBOL)
        db.flush()
        assert recovery.issue(db, interrupted, AT+3*U, allowed={"a:EURUSD"}) is None
        result = db.get(Preference, recovery.key("a", SYMBOL)).value
        assert result["unresolved"] == 18-filled
        assert result["state"] == ("received" if filled == 18 else "unverified")


def test_unsynchronized_response_never_populates_gap(database, interrupted):
    with database.begin() as db:
        frame = recovery.issue(db, interrupted, AT, allowed={"a:EURUSD"})
        rejected = answer(frame, []).model_copy(update={"reason": "unsynchronized"})
        with pytest.raises(CapabilityError):
            recovery.receive(db, interrupted, rejected.model_copy(update={"rows": [bar(-30)]}), AT)
        recovery.receive(db, interrupted, rejected, AT)
        value = db.get(Preference, recovery.key("a", SYMBOL)).value
        assert value["response"] == "unsynchronized"
        assert value["received"] == 0 and value["missing"] == 18
        assert value["state"] == "pending"
