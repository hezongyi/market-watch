"""Operator import. Default is a rolled-back dry run; --apply commits one transaction."""

import argparse
import json
import secrets
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select

from ..storage import Session
from . import models as m
from .archive import Writer, number, stamp
from .domain import digest


def read_statement(path):
    from lxml import html

    rows = html.parse(str(path)).xpath("//tr")
    account = None
    section = None
    items = []
    for index, row in enumerate(rows, 1):
        cells = [" ".join(c.text_content().split()) for c in row.xpath("./th|./td")]
        for cell in cells:
            if cell.startswith("Account:"):
                account = cell.split(":", 1)[1].strip()
            if cell.startswith("Currency:"):
                currency = cell.split(":", 1)[1].strip()
        if len(cells) == 1:
            section = cells[0]
        if len(cells) < 3 or not cells[0].isdigit():
            continue
        ticket, opened, side = cells[:3]
        if side in ("balance", "credit"):
            fact = dict(
                kind="cash",
                ticket=ticket,
                ended=stamp(opened),
                amount=number(cells[-1]),
                cash_type=side,
            )
        else:
            closed = section == "Closed Transactions:"
            market = side in ("buy", "sell")
            kind = (
                ("closed" if market else "ended_pending")
                if closed
                else ("position" if market else "pending")
            )
            if kind == "ended_pending" and "cancel" in cells[-1].lower():
                kind = "cancelled"
            fact = dict(
                ticket=ticket,
                kind=kind,
                side=side.replace(" ", "_"),
                symbol=cells[4].upper(),
                lots=number(cells[3]),
                unit="lots",
                opened=stamp(opened),
                open_price=number(cells[5]),
                sl=number(cells[6]),
                tp=number(cells[7]),
                ended=stamp(cells[8]) if closed else None,
            )
            if kind == "closed":
                for field, val in zip(
                    ("close_price", "commission", "tax", "swap", "profit"), cells[9:], strict=True
                ):
                    fact[field] = number(val)
            elif closed:
                fact["comment"] = cells[-1]
        items.append((index, fact))
    if not account or not items:
        raise ValueError("Statement header or details missing")
    return account, currency, items


def read_workbook(path):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = iter(book["Record"].values)
        next(rows)
        headers = next(rows)
        if list(headers[:12]) != [
            "Currency Pair",
            "Type",
            "Units",
            "OpenTime (ETC)",
            "OpenPrice",
            "Stop Loss",
            "Take Profit",
            "CloseTime (ETC)",
            "ClosePrice",
            "PL",
            "Transaction ID",
            "Account Id",
        ]:
            raise ValueError("Unknown workbook layout")
        for index, row in enumerate(rows, 3):
            if not any(v is not None for v in row):
                continue
            symbol, side, lots, opened, price, sl, tp, ended, close, pl, ticket, login = row
            yield (
                str(login).strip(),
                index,
                dict(
                    ticket=str(ticket).strip(),
                    kind="closed",
                    side=side.lower(),
                    symbol=symbol.upper(),
                    lots=number(lots),
                    unit="source_units",
                    opened=stamp(opened),
                    open_price=number(price),
                    sl=number(sl),
                    tp=number(tp),
                    ended=stamp(ended),
                    close_price=number(close),
                    profit=number(pl),
                ),
            )
    finally:
        book.close()


def run(db, workbook, statement, live_id, readers=()):
    login, currency, report = read_statement(statement)
    live = db.scalar(select(m.Account).where(m.Account.id == live_id).with_for_update())
    if not live or (
        live.identity["environment"],
        live.identity["login"],
        live.identity["currency"],
    ) != ("live", login, currency):
        raise ValueError("Explicit account binding does not match the statement")
    batches = defaultdict(list)
    digests = {
        name: sha256(path.read_bytes()).hexdigest()
        for name, path in (("statement", statement), ("workbook", workbook))
    }
    batches[login].extend(("statement", i, row) for i, row in report)
    for key, i, row in read_workbook(workbook):
        batches[key].append(("workbook", i, row))
    totals = Counter()
    visible = set(readers)
    visible.update(db.scalars(select(m.Grant.agent_id).where(m.Grant.account_id == live.id)))
    for key, values in sorted(batches.items()):
        if key == login:
            acct = live
        else:
            aid = str(uuid5(NAMESPACE_URL, "market-watch:personal-record-workbook:" + key))
            acct = db.scalar(select(m.Account).where(m.Account.id == aid).with_for_update())
            if acct is None:
                acct = m.Account(
                    id=aid,
                    identity=dict(
                        environment="archived", broker="", server="", currency="", login=key
                    ),
                    token_hash=digest(secrets.token_urlsafe(32)),
                    snapshot={"orders": []},
                )
                db.add(acct)
                db.flush()
            for reader in {"mobile-session", *visible}:
                if not db.get(m.Grant, (reader, aid)):
                    db.add(m.Grant(agent_id=reader, account_id=aid, write=False))
        writer = Writer(db, acct.id)
        known = set(
            db.scalars(
                select(m.ArchiveEvidence.id)
                .join(m.ArchiveOrder)
                .where(m.ArchiveOrder.account_id == acct.id)
            )
        )
        evidence = []
        for source, index, facts in values:
            locator = f"{digests[source]}:{index}"
            eid = digest([acct.id, source, locator])
            totals[source + "_" + facts["kind"]] += 1
            if eid in known:
                totals["already_imported"] += 1
                continue
            before = len(writer.rows)
            row, ev = writer.add(source, locator, facts, evidence_id=eid)
            totals["added" if len(writer.rows) > before else "linked"] += 1
            if source == "workbook" and "statement" in row.facts["sources"]:
                totals["workbook_statement_links"] += 1
            evidence.append(ev)
        db.flush()
        db.add_all(evidence)
        db.flush()
    return dict(accounts=len(batches), **totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--statement", type=Path, required=True)
    parser.add_argument("--live-account", required=True)
    parser.add_argument("--timezone", help="Verified IANA timezone of the statement account")
    parser.add_argument("--reader", action="append", default=[])
    parser.add_argument(
        "--account-metadata",
        type=Path,
        help="JSON map of source account login to confirmed broker and currency",
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with Session() as db:
        if args.timezone:
            from zoneinfo import ZoneInfo

            ZoneInfo(args.timezone)
            account = db.scalar(
                select(m.Account).where(m.Account.id == args.live_account).with_for_update()
            )
            if account is None:
                raise ValueError("Unknown account")
            account.identity = {**account.identity, "archive_timezone": args.timezone}
        result = run(db, args.workbook, args.statement, args.live_account, args.reader)
        if args.account_metadata:
            metadata = json.loads(args.account_metadata.read_text())
            for login, identity in metadata.items():
                account_id = str(
                    uuid5(NAMESPACE_URL, "market-watch:personal-record-workbook:" + login)
                )
                account = db.get(m.Account, account_id)
                if account is None or account.identity["environment"] != "archived":
                    raise ValueError("Metadata must identify an imported archived account")
                account.identity = {
                    **account.identity,
                    "broker": identity["broker"],
                    "currency": identity["currency"],
                }
        if args.apply:
            db.commit()
        else:
            db.rollback()
        print(json.dumps({"applied": args.apply, **result}))


if __name__ == "__main__":
    main()
