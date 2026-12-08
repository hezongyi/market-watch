"""Offline operator-only binding/grants. Reads secrets from files, never arguments."""

import argparse
import json
import secrets
from pathlib import Path

from ..storage import bootstrap, transaction
from .bridge import digest_token
from .models import Account, Grant
from .schemas import Identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("bind-demo", "bind-live"):
        bind = actions.add_parser(name)
        bind.add_argument("--identity-file", required=True)
        bind.add_argument("--token-output", required=True)
    grant = actions.add_parser("grant")
    grant.add_argument("--account-id", required=True)
    grant.add_argument("--agent-id", required=True)
    grant.add_argument("--write", action="store_true")
    enable = actions.add_parser("enable-demo")
    enable.add_argument("--account-id", required=True)
    disable = actions.add_parser("disable-demo")
    disable.add_argument("--account-id", required=True)
    args = parser.parse_args()
    bootstrap()
    with transaction() as db:
        if args.action in {"bind-demo", "bind-live"}:
            identity = Identity.model_validate_json(Path(args.identity_file).read_text())
            if args.action != "bind-" + identity.environment:
                raise ValueError("Binding environment must match requested action")
            if any((a.identity["broker"], a.identity["server"], a.identity["login"]) ==
                   (identity.broker, identity.server, identity.login) for a in db.query(Account)):
                raise ValueError("This broker account is already paired")
            token = secrets.token_urlsafe(48)
            row = Account(identity=identity.model_dump(), token_hash=digest_token(token), enabled=False)
            db.add(row)
            db.flush()
            db.add(Grant(agent_id="mobile-session", account_id=row.id, write=True))
            # O_EXCL via x avoids overwriting a working bridge token.
            import os
            descriptor = os.open(args.token_output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w") as target:
                target.write(json.dumps({"account_id": row.id, "token": token}))
            print(json.dumps({"account_id": row.id, "enabled": False}))
        elif args.action == "grant":
            if not db.get(Account, args.account_id):
                raise ValueError("Unknown account")
            row = db.get(Grant, (args.agent_id, args.account_id))
            if row:
                row.write = args.write
            else:
                db.add(Grant(account_id=args.account_id, agent_id=args.agent_id, write=args.write))
        else:
            row = db.get(Account, args.account_id)
            if not row or row.identity["environment"] != "demo":
                raise ValueError("Demo binding required")
            # Disabling blocks new execution without rewriting orders or results.
            from .service import account, set_execution
            from .schemas import ExecutionSwitch
            row = account(db, row.id)
            set_execution(db, row, ExecutionSwitch(account_id=row.id, environment="demo",
                          enabled=args.action == "enable-demo", idempotency_key="operator"), require_ready=False)


if __name__ == "__main__":
    main()
