"""Call the account-scoped MT4 trading tools over the official HTTPS MCP transport.

Credentials come from a private connection file. This client never approves a
plan, enables an account, or retries a write after a connection failure.
"""

import argparse
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from .mcp_connection import open_mcp_session
else:
    from mcp_connection import open_mcp_session

READ = frozenset({"trading_list_templates", "trading_list_positions", "trading_get_group", "trading_plan_history",
                  "trading_list_accounts", "trading_get_state", "trading_list_events", "trading_get_plan",
                  "trading_preview_plan", "trading_get_command", "trading_equity_history", "trading_monthly_pnl", "trading_monthly_orders", "trading_archive_orders", "trading_archive_detail"})
WRITE = frozenset({"trading_save_template", "trading_save_plan", "trading_submit_command", "trading_control_plan"})


class TradingClient:
    def __init__(self, session, config, instance, initialized, tools):
        self.session = session
        self.config = config
        self.instance = instance
        self.initialized = initialized
        self.tools = tools
        self.lock = asyncio.Lock()

    async def call(self, name=None, arguments=None):
        arguments = {} if arguments is None else arguments
        if not isinstance(arguments, dict):
            raise ValueError("Arguments must be a JSON object")
        if name and name not in READ | WRITE:
            raise ValueError("Only the account-scoped trading tools are supported")
        allowed = self.config.get("account_ids", [self.config.get("account_id")])
        if name and name != "trading_list_accounts" and (not arguments.get("account_id") or
                                                         arguments["account_id"] not in allowed):
            raise ValueError("Explicit account_id must match this connection's account")
        if name:
            advertised = next((t for t in self.tools if t.name == name), None)
            if advertised is None:
                raise ValueError("Tool is unavailable to this credential")
            if name in READ and (not advertised.annotations or not advertised.annotations.read_only_hint):
                raise ValueError("Read tool is not advertised as read-only")
            async with self.lock:
                # Reuse initialization/discovery and leave room under the default
                # 60 HTTP requests/minute quota. No write is automatically retried.
                await asyncio.sleep(1.3)
                result = (await self.session.call_tool(name, arguments)).model_dump(mode="json", by_alias=True)
        else:
            result = {"tools": [t.model_dump(mode="json", by_alias=True) for t in self.tools]}
        return {"instance": self.instance, "endpoint": self.config["url"],
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "tool": name or "tools/list", "arguments": arguments,
                "initialize": self.initialized.model_dump(mode="json", by_alias=True), "result": result}


@asynccontextmanager
async def open_client(config_path, instance):
    async with open_mcp_session(config_path, instance) as (session, config, initialized, tools):
        yield TradingClient(session, config, instance, initialized, tools)


async def invoke(config_path, instance, name=None, arguments=None):
    async with open_client(config_path, instance) as client:
        return await client.call(name, arguments)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", default="mw-dev")
    parser.add_argument("--config", required=True)
    parser.add_argument("--tool", choices=sorted(READ | WRITE))
    parser.add_argument("--args-file", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if bool(args.tool) != bool(args.args_file):
        parser.error("--tool and --args-file must be supplied together")
    arguments = json.loads(args.args_file.read_text()) if args.args_file else {}
    if not isinstance(arguments, dict):
        parser.error("Arguments file must contain a JSON object")
    # Refuse to overwrite evidence, including after a write with an uncertain result.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as target:
        json.dump({"instance": args.instance, "tool": args.tool or "tools/list",
                   "arguments": arguments, "status": "request_started_no_result_yet"}, target)
        target.flush()
        os.fsync(target.fileno())
        record = asyncio.run(invoke(args.config, args.instance, args.tool, arguments))
        target.seek(0)
        target.truncate()
        json.dump(record, target, ensure_ascii=False, indent=2)
        target.write("\n")
    ok = not record["result"].get("isError", False)
    print(json.dumps({"instance": args.instance, "tool": record["tool"], "ok": ok,
                      "saved": str(args.output)}))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Exceptions may contain request headers or account facts; do not echo them.
        print(f"MCP call stopped ({type(error).__name__}); do not resend with a new key. "
              "Check the original command/plan before any further write.", file=sys.stderr)
        sys.exit(1)
