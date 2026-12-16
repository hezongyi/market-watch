"""Transactionally durable results, optional delivery, no implicit trading approval."""

import pytest
from alerts import notification_center as center
from alerts.service import acknowledge
from alerts.storage import NoticeEvent, Notification, Outbox
from alerts.trading import models as m
from alerts.trading import service
from sqlalchemy import func, select
from test_trading_commands import (
    account_id,  # noqa: F401
    approved,
)


@pytest.mark.parametrize('push', [False, True])
def test_trade_result_projects_once_and_receipt_does_not_execute(database, account_id, push):  # noqa: F811
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        revision = db.get(m.Revision, (q.plan_id, q.version))
        # Test plan delivery policy; approval itself is exercised in HTTP/MCP tests.
        revision.spec = {**revision.spec, 'notify_ntfy': push}
        cmd = service.submit_command(db, acct, q)
        service.event(db, acct, 'command_unknown', {'state': 'unknown'}, plan_id=q.plan_id,
                      command_id=cmd['id'], key='same-result')
        db.flush()
        service.event(db, acct, 'command_unknown', {'state': 'unknown'}, plan_id=q.plan_id,
                      command_id=cmd['id'], key='same-result')
    with database.begin() as db:
        note = db.scalar(select(Notification).where(Notification.kind == 'trading'))
        ident = note.id
        assert note.signal_id is None
        assert note.status == ('pending' if push else 'recorded')
        assert db.scalar(select(func.count()).select_from(Outbox)) == int(push)
    while True:
        with database.begin() as db:
            if not center.project(db):
                break
    with database.begin() as db:
        view = center.system_notification(db, ident)
        assert view['source_kind'] == 'trading'
        assert view['kind'] == 'trade'
        assert view['context']['command_id'] == cmd['id']
        assert db.scalar(select(func.count()).select_from(NoticeEvent)) == 1
        acknowledge(db, ident)
        assert db.scalar(select(m.Command.state)) == 'accepted'
        assert db.scalar(select(func.count()).select_from(m.Command)) == 1


def test_offline_protection_delivery_retry_keeps_one_broker_action(database, account_id, tmp_path, monkeypatch):  # noqa: F811
    import json

    import httpx
    from alerts import notify
    from alerts.trading import management
    from test_notify import configure
    from test_trading_commands import snapshot
    from test_trading_management import roundtrip
    from test_trading_revisions import open_once, quote

    from adapters.mt4.agent.mock import MockTerminal

    configure(monkeypatch)
    terminal = MockTerminal(tmp_path / "offline.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal, notify=True)
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.apply_plan(db, acct, q)
        quote(acct, "1.09700")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    terminal.close()
    with database.begin() as db:
        cmd, = db.scalars(select(m.Command).where(m.Command.version == 2))
        assert cmd.state == "succeeded" and cmd.payload["action"] == "modify"
        row, = db.scalars(select(Outbox))
        ident = row.notification_id
        note = db.get(Notification, ident)
        assert note.payload["context"]["command_id"] == cmd.id
        assert note.payload["context"]["plan_id"] == q.plan_id
    clicks = []

    def send(request):
        clicks.append(json.loads(request.content)["click"])
        if len(clicks) == 1:
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(200, json={"id": "retried"})

    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        assert notify.deliver_once(client)
        with database.begin() as db:
            row, = db.scalars(select(Outbox))
            assert row.status == "pending"
            row.next_at = 0
            management.tick(db, service.account(db, account_id))
        assert notify.deliver_once(client)
        assert not notify.deliver_once(client)
    assert clicks == [notify.notification_link("trading", notification_id=ident)] * 2
    with database.begin() as db:
        row, = db.scalars(select(Outbox))
        assert row.status == "accepted" and row.attempts == 2
        assert db.scalar(select(func.count()).select_from(m.Command)) == 2
