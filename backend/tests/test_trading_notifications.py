"""Transactionally durable results, optional delivery, no implicit trading approval."""

import pytest
from alerts import notification_center as center
from alerts.service import acknowledge
from alerts.storage import NoticeEvent, Notification, Outbox
from alerts.trading import models as m
from alerts.trading import service
from sqlalchemy import func, select
from test_trading_commands import approved
from test_trading_management import account_id  # noqa: F401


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
