"""Call the eight Demo trading tools over the official HTTPS MCP transport.

Credentials come from a private connection file. This client never approves a
plan, enables an account, or retries a write after a connection failure.
"""

import argparse
import asyncio
import json
import os
import ssl
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams

READ = frozenset({"trading_get_state", "trading_list_events", "trading_get_plan",
                  "trading_preview_plan", "trading_get_command"})
WRITE = frozenset({"trading_save_plan", "trading_submit_command", "trading_control_plan"})


def connection(path, instance):
    config = json.loads(Path(path).expanduser().read_text())
    if config["instance"] != instance:
        raise ValueError("Connection belongs to a different instance")
    url = urlsplit(config["url"])
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment):
        raise ValueError("Use an HTTPS MCP endpoint without embedded credentials")
    token = Path(config["token_file"]).expanduser().read_text().strip()
    if not token or "\n" in token or "\r" in token:
        raise ValueError("Token file must contain a single token")
    tls = ssl.create_default_context()
    if config.get("ca_file"):
        tls.load_verify_locations(cafile=str(Path(config["ca_file"]).expanduser()))
    return config, token, tls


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
            raise ValueError("Only the eight trading tools are supported")
        if name and arguments.get("account_id") != self.config["account_id"]:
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
    config, token, tls = connection(config_path, instance)
    async with httpx2.AsyncClient(
        verify=tls, trust_env=False, follow_redirects=False,
        headers={"Authorization": "Bearer " + token}, timeout=45,
    ) as http:
        async with streamable_http_client(config["url"], http_client=http) as streams:
            async with ClientSession(streams[0], streams[1], read_timeout_seconds=45) as session:
                initialized = await session.initialize()
                tools, cursor = [], None
                seen = set()
                while True:
                    page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor) if cursor else None)
                    tools.extend(page.tools)
                    cursor = page.next_cursor
                    if not cursor:
                        break
                    if cursor in seen:
                        raise ValueError("Tool discovery cursor repeated")
                    seen.add(cursor)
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
