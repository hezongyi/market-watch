"""Generate an opt-in mw-dev compose overlay and exact-match TLS routes. No deployment."""

import argparse
import json
from pathlib import Path
from uuid import UUID


def render(accounts, template, directory):
    if (
        not accounts
        or any(str(UUID(a)) != a for a in accounts)
        or len(set(accounts)) != len(accounts)
    ):
        raise ValueError("unique canonical account UUIDs required")
    route = "    location / {"
    if template.count(route) < 1 or "proxy_pass http://development_web;" not in template:
        raise ValueError("unexpected TLS template")
    routes = "".join(
        f"""    location = /api/trading/bridge/{a} {{
        proxy_pass http://oms_gateway;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
        access_log off;
    }}
"""
        for a in accounts
    )
    conf = template.replace(
        "upstream development_web {",
        """upstream oms_gateway {
    zone oms_gateway 64k;
    server oms-gateway:8000 resolve;
}
upstream development_web {""",
        1,
    ).replace(route, routes + route, 1)
    gateway = dict(
        image="${MW_API_IMAGE:?}",
        user="${MW_APP_UID:?}:${MW_APP_GID:?}",
        env_file="${MW_PRIVATE_DIR:?}/backend.env",
        environment={
            "ALERTS_DATABASE_EXPECTED_VERSION": "140024",
            "ALERTS_TRADING_RUNTIME_ENABLED": "true",
            "ALERTS_DATABASE_APPLICATION_NAME": "mw-dev-oms-gateway",
            "ALERTS_DATABASE_POOL_SIZE": "2",
            "ALERTS_DATABASE_MAX_OVERFLOW": "0",
            "ALERTS_OMS_GATEWAY_ACCOUNTS": json.dumps(accounts),
        },
        command=[
            "uvicorn",
            "alerts.trading.gateway:app",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--no-access-log",
            "--log-level",
            "warning",
        ],
        depends_on={"migrate": {"condition": "service_completed_successfully"}},
        healthcheck=dict(
            test=[
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz',timeout=3)",
            ],
            interval="10s",
            timeout="4s",
            retries=5,
        ),
        mem_limit="512m",
        cpus=0.5,
        restart="unless-stopped",
        logging={"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
    )
    return conf, {
        "services": {
            "oms-gateway": gateway,
            "tls": {
                "volumes": [
                    f"{directory.resolve()}/gateway-tls.conf:/etc/nginx/conf.d/default.conf:ro"
                ]
            },
        }
    }


if __name__ == "__main__":
    import os

    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--account", action="append", required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    tls, compose = render(
        args.account, Path(__file__).with_name("development-tls.conf").read_text(), args.output
    )
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (args.output / "gateway-tls.conf").write_text(tls)
    (args.output / "compose.json").write_text(json.dumps(compose, indent=2))
