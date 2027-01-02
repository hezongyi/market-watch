"""Offline schema-1 probe. Mount trusted source trees as /work/old and /work/new."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def step(tree, action, cp=None, **params):
    with tempfile.TemporaryDirectory() as cwd:
        env = dict(
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONPATH=f"/work/{tree}/backend:/work/{tree}",
            HOME=cwd,
            ALERTS_DATABASE_URL="sqlite://",
        )
        raw = subprocess.check_output(
            [sys.executable, "-m", "alerts.simulation.sandbox"],
            cwd=cwd,
            env=env,
            timeout=60,
            input=json.dumps(dict(action=action, params=params, checkpoint=cp)).encode(),
        )
        out = json.loads(raw)
        assert "error" not in out, (tree, action, out.get("error"))
        return out


def facts(r):
    snap = r["state"]["snapshot"]
    return [
        [
            tuple(
                o.get(k)
                for k in ("status", "order_type", "lots", "open_price", "sl", "tp", "close_price")
            )
            for o in snap[group]
        ]
        for group in ("orders", "history")
    ]


def compare(buy):
    out = step("old", "create", sample="buy" if buy else "sell")
    draft = out["state"]["plans"][0]
    auth = step("old", "preview", out["checkpoint"], plan_id=draft["id"])["result"]["activation"]
    args = dict(
        plan_id=draft["id"],
        version=1,
        digest=draft["digest"],
        idempotency_key="start",
        expires=auth["expires"],
        token=auth["token"],
    )
    left, right = [step(v, "activate", out["checkpoint"], **args) for v in ("old", "new")]
    assert facts(left) == facts(right) and len(facts(left)[0]) == 3

    def ids(r):
        return {o["ticket"] for k in ("orders", "history") for o in r["state"]["snapshot"][k]}

    a, b = ids(left), ids(right)
    assert len(a) == len(b) == 3
    for i, (bid, ask) in enumerate(
        [("1.10190", "1.10200"), ("1.10410", "1.10420"), ("1.10800", "1.10810")]
        if buy
        else [("1.09800", "1.09810"), ("1.09590", "1.09600"), ("1.09190", "1.09200")]
    ):
        left, right = (
            step("old", "quote", right["checkpoint"], bid=bid, ask=ask),
            step("new", "quote", left["checkpoint"], bid=bid, ask=ask),
        )
        a, b = b, a
        assert ids(left) == a and ids(right) == b
        assert facts(left) == facts(right), (i, facts(left), facts(right))
        assert len(left["actions"]) == len(right["actions"]) == [0, 3, 0][i]
        if i == 1:
            assert all(o[3] == o[4] for o in facts(left)[0])
    assert len(facts(left)[1]) == 3 and not facts(left)[0]
    print(
        "buy" if buy else "sell",
        "old/new alternating schema 1, 3 fills, 3 stops, 3 exits OK",
        flush=True,
    )


if __name__ == "__main__":
    for tree in ("old", "new"):
        if not Path(f"/work/{tree}/backend/alerts/simulation/sandbox.py").is_file():
            sys.exit(f"Missing source tree /work/{tree}")
    compare(True)
    compare(False)
