#!/usr/bin/env bash
# Local development image only. No host ports, shared volumes, or existing accounts.
set -euo pipefail
image=${1:?local omsv3 image}
[[ "$image" =~ ^market-watch-api:omsv3-[a-f0-9]{8}$ ]] || exit 2
cd "$(dirname "$0")/.."
lab="oms-test-$(openssl rand -hex 6)"
tmp=$(mktemp -d)
chmod 700 "$tmp"
trap 'docker rm -f "$lab-tls" "$lab-worker" "$lab-gw" "$lab-pg" >/dev/null 2>&1 || true; docker network rm "$lab" >/dev/null 2>&1 || true; rm -rf "$tmp"' EXIT
docker network create --internal "$lab" >/dev/null
export POSTGRES_PASSWORD=$(openssl rand -hex 16)
docker run -d --network "$lab" --network-alias db --name "$lab-pg" --tmpfs /var/lib/postgresql/data:size=512m -e POSTGRES_PASSWORD -e POSTGRES_DB=oms_lab_test postgres:14.24-bookworm >/dev/null
for _ in {1..25}; do
  if docker exec "$lab-pg" pg_isready -h 127.0.0.1 -U postgres -d oms_lab_test >/dev/null; then break; fi
  sleep 1
done
aid=$(python -c 'import uuid;print(uuid.uuid4())')
export ALERTS_DATABASE_URL="postgresql+psycopg://postgres:$POSTGRES_PASSWORD@db/oms_lab_test"
args=(--network "$lab" -e ALERTS_DATABASE_URL -e ALERTS_DATABASE_EXPECTED_VERSION=140024 -e ALERTS_TRADING_RUNTIME_ENABLED=true
  -e ALERTS_DELIVERY_ENABLED=false -e ALERTS_OMS_GATEWAY_ACCOUNTS="[\"$aid\"]" -e ALERTS_OMS_COMPUTE_PAIRS="[\"$aid:EURUSD\"]")
# Only import the synthetic contracts. The runtime image does not need pytest.
cat >"$tmp/lab.py" <<'PY'
import os, json, time, ssl
from alerts.storage import transaction,bootstrap,now_ms
from alerts import runtime_health
from alerts.trading import bridge,gateway,service,models as m,schemas as s
from alerts.trading.domain import digest
from alerts.config import settings
from sqlalchemy import text
aid=next(iter(settings.oms_gateway_accounts))
assert settings.database_url.endswith("/oms_lab_test")
PY
sed -n '/^def snapshot()/,/^@pytest.fixture/{ /^@pytest.fixture/!p; }; /^def draft(/,/^def test_unapproved/{ /^def test_unapproved/!p; }' backend/tests/test_trading_commands.py >>"$tmp/lab.py"
(cat "$tmp/lab.py"; cat <<'PY'
bootstrap()
with transaction() as db:
    assert db.scalar(text("show server_version_num"))=="140024"
    db.add(m.Account(id=aid,identity=snapshot().identity.model_dump(),token_hash=bridge.digest_token("fixture"),enabled=True))
    db.flush()
    gateway.set_owner(db,aid,dedicated=True)
PY
) | docker run --rm -i "${args[@]}" "$image" python -
openssl req -x509 -nodes -newkey rsa:2048 -days 1 -keyout "$tmp/key" -out "$tmp/cert" -subj /CN=gateway -addext subjectAltName=DNS:gateway 2>/dev/null
chmod 644 "$tmp/cert"
python deploy/ubuntu/oms_gateway.py --account "$aid" --output "$tmp/gateway"
docker run -d "${args[@]}" --name "$lab-worker" --memory=512m --cpus=0.5 "$image" python -m alerts.runtime --profile trading >/dev/null
docker run -d "${args[@]}" --name "$lab-gw" --network-alias oms-gateway "$image" uvicorn alerts.trading.gateway:app --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
docker run -d --network "$lab" --name "$lab-tls" --network-alias gateway \
  -v "$tmp/key:/certs/key.pem:ro" -v "$tmp/cert:/certs/cert.pem:ro" \
  -v "$tmp/gateway/gateway-tls.conf:/etc/nginx/conf.d/default.conf:ro" nginx:1.28-alpine >/dev/null
(cat "$tmp/lab.py"; cat <<'PY'
from websockets.sync.client import connect
for _ in range(30):
    with transaction() as db:
        health=runtime_health.summary(db,runtime_health.TRADING_ROLES)
        if len(health)==3 and all(x.get("last_success_at") for x in health):
            print([(x["role"],x["state"]) for x in health])
            break
    time.sleep(1)
else:
    raise RuntimeError("missing worker progress")
import http.client
for _ in range(25):
    tls=http.client.HTTPSConnection("gateway",context=ssl.create_default_context(cafile="/tmp/cert"),timeout=4)
    try:
        tls.request("GET",f"/api/trading/bridge/{aid}")
        if tls.getresponse().status==404:
            break
    finally:
        tls.close()
    time.sleep(1)
else:
    raise RuntimeError("dedicated route not ready")
with connect(f"wss://gateway/api/trading/bridge/{aid}",ssl=ssl.create_default_context(cafile="/tmp/cert"),
             additional_headers={"X-Bridge-Token":"fixture"},proxy=None,open_timeout=10) as ws:
    generation=json.loads(ws.recv(timeout=5))["generation"]
    for seq in range(1,101):
        sample=snapshot().model_dump()
        sample["sequence"]=seq
        ws.send(json.dumps(dict(type="snapshot",body=sample)))
        assert json.loads(ws.recv(timeout=5))["for"]=="snapshot"
    with transaction() as db:
        a=service.account(db,aid)
        assert a.generation==generation and a.sequence==100
        cmd=service.submit_command(db,a,approved(db,a))
    assert json.loads(ws.recv(timeout=5))["command_id"]==cmd["id"]
    order=dict(ticket="42",symbol="EURUSD",order_type="buy",lots="0.10",open_price="1.10010",
               sl="1.09000",tp="1.12000",status="position",broker_time="native")
    receipt=dict(command_id=cmd["id"],state="succeeded",evidence=dict(broker_verified=True,
                intent_hash=digest(cmd["payload"]),order=order))
    ws.send(json.dumps(dict(type="receipt",body=receipt)))
    assert json.loads(ws.recv(timeout=5))["for"]=="receipt"
with transaction() as db:
    assert db.get(m.Command,cmd["id"]).state=="succeeded"
    assert db.get(m.Account,aid).generation==generation
    gateway.set_owner(db,aid,dedicated=False)
    print("PASS synthetic WSS with trading only, 100 frames, receipt, rollback")
PY
) | docker run --rm -i "${args[@]}" -v "$tmp/cert:/tmp/cert:ro" "$image" python -
