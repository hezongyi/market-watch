"""Read-only HTTPS preflight and evidence template. This tool never submits an order."""

import argparse
import json
import ssl
import time
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request

SYMBOLS = ("EURUSD", "XAUUSD", "USDCAD")
STEPS = (
    "protected_market_buy_sell", "four_pending_order_types", "modify_preserves_protection",
    "cancel_pending", "partial_close_ticket_and_quantity", "full_close_and_history",
    "same_request_no_duplicate", "lost_receipt_reconcile_without_resend",
    "approved_plan_entry_protection_exits", "expiry_cancel_and_positive_proof_archive",
)


def fresh(value, at):
    return isinstance(value, int) and value > 0 and 0 <= at - value <= 15000


def assess(state, expected, *, at=None, local=None, btc_only=False):
    symbols = ('BTCUSD',) if btc_only else SYMBOLS
    at = int(time.time() * 1000) if at is None else at
    identity, snap = state.get("identity", {}), state.get("snapshot", {})
    # HTTP intentionally masks the login. Full-login equality belongs to local
    # diagnostics; account UUID and all other binding fields remain exact here.
    same = all(identity.get(k) == expected.get(k) for k in
               ("broker", "server", "environment", "currency", "terminal_id"))
    same = same and identity.get("login") == "••••" + expected.get("login", "")[-3:]
    contracts = {r["symbol"]: r for r in snap.get("instruments", [])}
    blockers = state.get("blockers", [])
    commands = [c for p in state.get("plans", []) for c in p.get("commands", [])]
    active_commands = sum(c.get("state") in {"accepted", "dispatched", "executing", "unknown"} for c in commands)
    active_plans = sum(p.get("state") in {"active", "paused_entries", "expiring"} for p in state.get("plans", []))
    checks = dict(demo=identity.get("environment") == "demo", backend_binding=same,
                  local_binding=bool(local and fresh(local.get("sampled_at"), at) and local.get("demo_binding") and
                                     local.get("snapshot", {}).get("identity_matches") and
                                     local.get("snapshot", {}).get("fresh_file")),
                  local_journal_settled=bool(local and local.get("journal", {}).get("exists") and
                                            local.get("journal", {}).get("awaiting_result") == 0 and
                                            not local.get("journal", {}).get("error")),
                  supported_currency=identity.get("currency") in {"USD", "CHF"},
                  contracts=all(contracts.get(s, {}).get("version") for s in symbols),
                  bridge_fresh=fresh(state.get("observed_at"), at),
                  snapshot_fresh=fresh(snap.get("captured_at"), at),
                  ea_online=bool(snap.get("ea_online")), broker_online=bool(snap.get("broker_online")),
                  complete=bool(snap.get("complete")), no_snapshot_errors=not snap.get("errors"),
                  empty_orders=not snap.get("orders") and state.get("page", {}).get("orders_total", 0) == 0,
                  no_unknown_results="RESULT_UNKNOWN" not in blockers,
                  all_plans_read=state.get("page", {}).get("next_plan_offset") is None,
                  no_active_commands=active_commands == 0, no_active_plans=active_plans == 0)
    quotes = {symbol: fresh(snap.get("quotes", {}).get(symbol, {}).get("observed_at"), at)
              for symbol in symbols}
    fx = identity.get("currency") == "USD" or fresh((snap.get("usd_chf_quote") or {}).get("observed_at"), at)
    if btc_only:
        contract = contracts.get("BTCUSD", {})
        checks["linear_usd"] = Decimal(contract.get("usd_contract_size") or "0") > 0
        checks["btc_tradable"] = contract.get("trade_allowed") is True
        checks["duka_binding"] = state.get("capture_sources", {}).get("BTCUSD", {}).get(
            "composite_id") == "mt4-btc:" + state.get("id", "")
    prepared = all(checks.values())
    ready = prepared and all(quotes.values()) and (btc_only or fx) and not blockers and bool(snap.get("trading_allowed"))
    # Never include server strings, full login, cookie, config, payload or raw exceptions.
    return dict(schema="mt4-demo-acceptance-v1", sampled_at=at, currency=identity.get("currency"),
                read_only=True, checks=checks, quote_fresh=quotes, fx_fresh=fx, fx_required=not btc_only,
                trading_enabled=bool(snap.get("trading_allowed")),
                blocker_codes=[b for b in blockers if b in {
                    "RESULT_UNKNOWN", "ACCOUNT_DISABLED", "BRIDGE_OFFLINE", "SNAPSHOT_STALE",
                    "EA_ONLINE", "BROKER_ONLINE", "TRADING_ALLOWED", "COMPLETE", "SNAPSHOT_ERRORS", "DEMO_ONLY"}],
                prepared=prepared, ready_for_market_tests=ready,
                execution_log=[dict(step=step, status="not_run", request_id=None, command_id=None,
                                    broker_ticket=None, observed_at=None, result=None) for step in STEPS])


def read_state(origin, account_id, cookie, *, cafile=None):
    parsed = urlparse(origin)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Use a trusted HTTPS origin without embedded credentials")
    request = Request(origin.rstrip("/") + "/api/trading/state?" + urlencode({"account_id": account_id}),
                      headers={"Cookie": cookie}, method="GET")
    # Redirects could forward an authentication cookie to a different host.
    from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError("Preflight does not follow redirects")

    opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=cafile)))
    with opener.open(request, timeout=15) as response:
        raw = response.read(5_000_001)
        if len(raw) > 5_000_000:
            raise ValueError("State response too large")
        state = json.loads(raw)
    if state.get("id") != account_id:
        raise ValueError("Backend returned a different account")
    # A queued command in an older plan is not in the local executor journal yet.
    # Read every plan page before declaring the account idle. Cap malformed or
    # changing pagination rather than ever treating an incomplete scan as ready.
    seen = set()
    while (offset := state.get("page", {}).get("next_plan_offset")) is not None:
        if offset in seen or len(seen) >= 500:
            raise ValueError("Plan pagination did not finish")
        seen.add(offset)
        next_request = Request(origin.rstrip("/") + "/api/trading/state?" +
                               urlencode({"account_id": account_id, "plan_offset": offset}),
                               headers={"Cookie": cookie}, method="GET")
        with opener.open(next_request, timeout=15) as response:
            raw = response.read(5_000_001)
            if len(raw) > 5_000_000:
                raise ValueError("State response too large")
            page = json.loads(raw)
        if page.get("id") != account_id or page.get("generation") != state.get("generation"):
            raise ValueError("Account or executor changed during pagination")
        state["plans"] = [*state.get("plans", []), *page.get("plans", [])]
        state["page"]["next_plan_offset"] = page.get("page", {}).get("next_plan_offset")
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--binding-file", required=True, type=Path)
    parser.add_argument("--session-file", required=True, type=Path)
    parser.add_argument("--local-report", required=True, type=Path)
    parser.add_argument("--ca-file")
    parser.add_argument("--btc-only", action="store_true", help="Check only the Dukascopy BTCUSD demo contract")
    parser.add_argument("--mode", choices=("preparation", "market-open"), default="preparation")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        binding = json.loads(args.binding_file.read_text(encoding="utf-8-sig"))
        session = json.loads(args.session_file.read_text(encoding="utf-8-sig"))
        local = json.loads(args.local_report.read_text(encoding="utf-8-sig"))
        local = local.get("local", local)
        state = read_state(args.origin, args.account_id, session["cookie"], cafile=args.ca_file)
        report = assess(state, binding["identity"], local=local, btc_only=args.btc_only)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"error": type(error).__name__, "message": "Preflight failed; no trading write attempted"}))
        return 2
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("prepared", "ready_for_market_tests", "read_only")}))
    return 0 if report["prepared" if args.mode == "preparation" else "ready_for_market_tests"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
