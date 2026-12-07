"""Authenticated, TLS-verified MCP connection and discovery for local clients."""
import json
import ssl
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams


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


@asynccontextmanager
async def open_mcp_session(config_path, instance):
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
                yield session, config, initialized, tools
