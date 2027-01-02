"""Authenticated development sessions. A worker never sees the backing store."""

import hashlib
import json
import subprocess
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import HTTPException, Response
from pydantic import Field, model_validator
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from ..capabilities.context import CapabilityError
from ..capabilities.models import Input, Record
from ..capabilities.registry import Capability
from ..config import settings
from ..storage import Audit, now_ms, transaction
from ..trading.models import Simulation
from .sandbox import Busy, execute


class SimulationRequest(Input):
    action: Literal[
        "create",
        "inspect",
        "lookup",
        "advance",
        "target",
        "share",
        "trend",
        "entry_stop",
        "approve",
        "manual",
        "apply",
        "control",
        "quote",
        "save",
        "preview",
        "review",
        "activate",
        "pause",
        "resume",
        "end",
    ]
    session_id: UUID | None = None
    account_id: str | None = Field(None, max_length=48)
    version: int = Field(ge=0, strict=True)
    idempotency_key: str = Field(min_length=1, max_length=100)
    params: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def check(self):
        if self.action == "create":
            if self.session_id or self.account_id or self.version:
                raise ValueError("新会话由系统分配")
        elif not self.session_id or self.account_id != "sim-" + str(self.session_id):
            raise ValueError("请核对模拟账户")
        fields = {
            "create": {"sample", "source", "frame", "at", "balance", "parent", "model", "allow_gaps"},
            "quote": {"bid", "ask"},
            "preview": {"plan_id"},
            "advance": {"unit", "layout"},
            "pause": {"layout"},
            "target": {"ticket", "target"},
            "share": {"agent"},
        }
        if self.action in fields and set(self.params) - fields[self.action]:
            raise ValueError("不支持的参数")
        if self.action == "create" and self.params.get("sample", "empty") not in (
            "empty",
            "buy",
            "sell",
        ):
            raise ValueError("未知样例")
        if self.action in {"inspect", "resume", "end"} and self.params:
            raise ValueError("请核对参数")
        if len(json.dumps(self.params)) > 65536 or "account_id" in self.params:
            raise ValueError("参数超出范围")
        return self


def reject(code="FORBIDDEN", message="无法访问该模拟会话"):
    raise CapabilityError(code, message)


def authorize(ctx, db):
    if not settings.oms_development_simulation:
        reject()
    if ctx is not None:
        from ..mcp.adapter import reauthorize

        if ctx.agent_id not in settings.oms_simulation_agents:
            reject()
        reauthorize(db, ctx, CAPABILITY)


def bind_view(data, account):
    if isinstance(data, dict):
        return {
            k: account if k == "account_id" and v == "isolated" else bind_view(v, account)
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [bind_view(v, account) for v in data]
    return data


def digest_params(params):
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()


def require_checkpoint(checkpoint, view, practice):
    """Only resume from evidence saved with this cursor. Inspection stays read-only."""
    def incompatible(field):
        reject("SIMULATION_INVALID", f"检查点缺少或不匹配 {field}，无法续跑，原记录保留")

    if not isinstance(checkpoint, dict) or checkpoint.get("schema") != 1:
        incompatible("schema")
    for field in ("oms", "broker", "minutes"):
        if not isinstance(checkpoint.get(field), str) or not checkpoint[field]:
            incompatible(field)
    if not isinstance(checkpoint.get("quotes"), dict):
        incompatible("quotes")
    if type(checkpoint.get("at")) is not int or checkpoint["at"] != view.get("at"):
        incompatible("at")
    saved = checkpoint.get("practice")
    if "practice" not in checkpoint or (not practice and saved is not None):
        incompatible("practice")
    if practice:
        config = view.get("playback")
        if not isinstance(saved, dict) or not isinstance(config, dict):
            incompatible("playback")
        for field in ("symbol", "balance", "model"):
            if field not in saved or saved[field] != config.get(field):
                incompatible(field)
        if "allow_gaps" not in saved or saved["allow_gaps"] is not config.get("allow_gaps", False):
            incompatible("allow_gaps")
        if saved.get("gaps", {}) != config.get("gaps", {}):
            incompatible("gaps")


def run(ctx, q, *, practice=False):
    from . import playback

    modeled = q.action in {"preview", "activate", "approve", "manual", "control", "apply", "lookup"}
    if practice and (
        ctx is not None
        or not (modeled and q.params)
        and q.action
        not in {
            "create",
            "inspect",
            "pause",
            "resume",
            "end",
            "advance",
            "save",
            "trend",
            "review",
            "entry_stop",
        }
    ):
        reject("NO_QUOTE", "仅有分钟柱，可观察、画线和保存草稿，缺连续双边报价，无法模拟成交")
    if not practice and q.action == "create" and set(q.params) - {"sample"}:
        reject()
    if not practice and "layout" in q.params:
        reject()
    page = config = None
    subject = "agent:" + ctx.agent_id if ctx else "mobile"
    if practice:
        subject = "practice:mobile"
    key = hashlib.sha256(json.dumps([subject, q.idempotency_key]).encode()).hexdigest()
    intent = hashlib.sha256(
        json.dumps(q.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    sid = str(q.session_id or uuid5(NAMESPACE_URL, "oms:" + key))
    with transaction() as db:
        if not practice:
            authorize(ctx, db)
        row = db.get(Simulation, sid)
        if row:
            if subject not in {row.owner, row.view.get("shared")}:
                reject()
            if practice and q.action != "end":
                playback.verify(db, row.view["playback"])
                if modeled and (
                    not row.view["playback"].get("model") or row.view["playback"].get("blocked")
                ):
                    reject("NO_QUOTE", "当前会话不能模拟成交")
            if q.action == "share" and subject != row.owner:
                reject()
            if q.action == "lookup":
                prior = row.receipts.get(key)
                if not prior:
                    return {"found": False}
                if prior.get("activation") != digest_params(q.params):
                    reject("IDEMPOTENCY_CONFLICT", "原启动参数不一致")
                return {"found": True, "plan_id": q.params["plan_id"]}
            if q.action != "inspect" and key in row.receipts:
                old = row.receipts[key]
                if old["intent"] != intent:
                    reject("IDEMPOTENCY_CONFLICT", "同一请求编号的参数已变化")
                return old["response"]
            if row.status == "active" and now_ms() - row.updated_at >= 1800000:
                if q.action != "inspect":
                    reject("PAUSED", "会话闲置已暂停，请刷新后继续")
                # Pause by optimistic version, never rewind a concurrent action.
                view = {**row.view, "status": "paused", "version": row.version + 1}
                changed = db.execute(
                    update(Simulation)
                    .where(Simulation.id == sid, Simulation.version == row.version)
                    .values(
                        status="paused", version=row.version + 1, view=view, updated_at=now_ms()
                    )
                ).rowcount
                if not changed:
                    reject("VERSION_CONFLICT", "会话已变化，请刷新")
                return view
            if q.action == "inspect":
                return row.view
            if row.version != q.version or row.status == "ended":
                reject("VERSION_CONFLICT", "模拟会话已变化，请刷新")
            if row.status == "paused" and q.action not in {"resume", "end"}:
                reject("PAUSED", "请先继续模拟")
            if len(row.receipts) >= 500 and q.action != "end":
                reject("LIMIT", "模拟操作达到上限，请结束并保存结果")
            checkpoint, receipts, view, owner = row.checkpoint, row.receipts, row.view, row.owner
            if q.action not in {"end", "pause", "share"}:
                require_checkpoint(checkpoint, view, practice)
        elif q.action != "create":
            reject()
        else:
            checkpoint, receipts, view, owner = None, {}, {}, subject
        if practice and q.action != "end":
            config, page = playback.prepare(db, q, view)
    version = q.version + 1
    if q.action in ("pause", "resume", "end", "share"):
        if q.action == "share":
            agent = q.params.get("agent")
            if agent and agent != "mobile" and agent not in settings.oms_simulation_agents:
                reject()
            view = dict(
                view,
                shared=("mobile" if agent == "mobile" else "agent:" + agent) if agent else None,
            )
        response = {}
        if q.action == "end":
            checkpoint = {}
    else:
        try:
            output = execute(
                dict(
                    action=q.action,
                    params=q.params,
                    checkpoint=checkpoint,
                    **({"page": page} if page else {}),
                )
            )
        except Busy as e:
            reject("BUSY", str(e))
        except (OSError, ValueError, subprocess.SubprocessError):
            reject("SIMULATION_UNAVAILABLE", "模拟执行失败，原会话未改变")
        if output.get("error"):
            reject("SIMULATION_INVALID", output["error"])
        if q.action in ("preview", "review", "trend", "entry_stop"):
            with transaction() as db:
                if not practice:
                    authorize(ctx, db)
                if practice:
                    playback.verify(db, config)
                current = db.get(Simulation, sid)
                if not current or current.version != q.version:
                    reject("VERSION_CONFLICT", "会话已变化，请重新审阅")
                return dict(
                    result=bind_view(output["result"], q.account_id),
                    version=q.version,
                    session_id=sid,
                    account_id=q.account_id,
                    status=current.status,
                )
        checkpoint = output.pop("checkpoint")
        view = dict(
            state=output.pop("state"),
            history=output.pop("history"),
            events=output.pop("events"),
            bars=output.pop("bars"),
            at=checkpoint["at"],
            shared=view.get("shared"),
        )
        if practice:
            view["archive"] = output.pop("archive")
            if config.get("allow_gaps"):
                config["gaps"] = checkpoint["practice"].get("gaps", {})
            if stopped := output.pop("blocked", None):
                config.update(blocked=stopped, last_bar=checkpoint["at"])
        response = output
    status = {"pause": "paused", "end": "ended"}.get(q.action, "active")
    if config:
        view["playback"] = config
    view = dict(view, session_id=sid, account_id="sim-" + sid, version=version, status=status)
    view["state"]["id"] = view["account_id"]
    view = bind_view(view, view["account_id"])
    response = bind_view(response, view["account_id"])
    response.update(session_id=sid, account_id=view["account_id"], version=version, status=status)
    receipts = {**receipts, key: dict(intent=intent, response=response)}
    if q.action == "activate":
        receipts[key]["activation"] = digest_params(q.params)
    if len(json.dumps(receipts)) > 4 * 1024**2 and status != "ended":
        reject("LIMIT", "会话存储已满")
    values = dict(
        owner=owner,
        version=version,
        status=status,
        updated_at=now_ms(),
        view=view,
        checkpoint=checkpoint,
        receipts=receipts,
    )
    try:
        with transaction() as db:
            if not practice:
                authorize(ctx, db)
            if practice and config:
                playback.verify(db, config)
            if q.action == "create":
                db.add(Simulation(id=sid, **values))
            else:
                changed = db.execute(
                    update(Simulation)
                    .where(Simulation.id == sid, Simulation.version == q.version)
                    .values(**values)
                ).rowcount
                if not changed:
                    reject("VERSION_CONFLICT", "模拟会话已变化，请刷新")
            db.add(
                Audit(
                    kind="oms_simulation",
                    details=dict(subject=subject, action=q.action, session=sid, version=version),
                )
            )
    except IntegrityError:
        reject("VERSION_CONFLICT", "会话已创建，请用原编号重试")
    return response


CAPABILITY = Capability(
    "trading_simulation",
    "Isolated EURUSD development session only. No MT4 access.",
    SimulationRequest,
    Record,
    frozenset({"trading:validate"}),
    "write",
    run,
)


def mount(routes):
    @routes.get("/practice")
    def practice_home(response: Response):
        from .playback import home

        response.headers["Cache-Control"] = "private, no-store"
        with transaction() as db:
            return home(db)

    @routes.post("/practice")
    def practice_session(q: SimulationRequest, response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return run(None, q, practice=True)
        except CapabilityError as e:
            raise HTTPException(403 if e.code == "FORBIDDEN" else 409, e.result()) from None

    @routes.post("/simulations")
    def simulation(q: SimulationRequest, response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return run(None, q)
        except CapabilityError as e:
            raise HTTPException(403 if e.code == "FORBIDDEN" else 409, e.result()) from None
