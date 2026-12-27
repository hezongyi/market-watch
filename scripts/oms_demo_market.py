"""Operator actions for reviewed development combinations. Defaults to rollback."""

import argparse
import json
from pathlib import Path

from alerts.storage import MarketDataset, now_ms, transaction
from alerts.trading import gateway, market_binding, market_setup, service


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("history", "pair", "select", "gateway", "public"))
    p.add_argument("--account", required=True)
    p.add_argument("--dataset")
    p.add_argument("--profile", type=Path)
    p.add_argument("--symbol", choices=("EURUSD", "USDCAD", "XAUUSD"))
    p.add_argument("--revision")
    p.add_argument("--review")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    with transaction() as db:
        acct = service.account(db, args.account)
        if acct.identity.get("environment") != "demo":
            p.error("Demo only")
        profile = json.loads(args.profile.read_text()) if args.profile else None
        output = {"action": args.action, "applied": args.apply}
        if args.action in ("history", "pair"):
            dataset = db.get(MarketDataset, args.dataset) if args.dataset else None
            if not dataset or not profile:
                p.error("explicit dataset and reviewed profile required")
            if args.action == "history":
                output["dataset"], output["version"] = market_setup.history_candidate(
                    db, dataset, profile
                )
            else:
                output["revision"] = market_setup.prepare(db, acct, dataset, profile)
        elif args.action == "select":
            if not (args.review and args.symbol and args.revision):
                p.error("symbol, revision and review required")
            market_binding.choose(
                db, acct, args.symbol, args.revision, review=args.review, at=now_ms()
            )
        else:
            gateway.set_owner(db, acct.id, dedicated=args.action == "gateway")
        if not args.apply:
            db.rollback()
    print(json.dumps(output))


if __name__ == "__main__":
    main()
