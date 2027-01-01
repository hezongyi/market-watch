"""Short authorization transactions and a bounded on-demand validation queue."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace
from typing import Literal

from fastapi import HTTPException, Response
from fastapi import Query as Parameter
from fastapi.encoders import jsonable_encoder
from pydantic import Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .. import build_info
from ..capabilities.context import CapabilityError
from ..capabilities.models import Input, Record
from ..capabilities.registry import Capability
from ..storage import Audit, now_ms, transaction
from ..trading import models as m
from ..trading import schemas as s
from ..trading import service
from ..trading.domain import digest, fail
from . import history, retention
from .freeze import freeze
from .sandbox import Busy, execute
from .verdict import QUICK, SCENARIOS

POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="oms-validation")
MOBILE = SimpleNamespace(agent_id="mobile-session")


class Stamp(Input):
    generation: int
    sequence: int
    captured_at: int
    guard: str | None = Field(
        None, pattern="^[a-f0-9]{64}$", exclude_if=lambda value: value is None
    )


class Request(Input):
    account_id: s.Identifier
    plan_id: s.Identifier | None = None
    version: int | None = Field(None, gt=0)
    candidate_version: int | None = Field(None, gt=0)
    draft_spec: s.PlanSpec | None = None
    mode: Literal["check", "quick", "fault", "account"] = "quick"
    origin: Literal["start", "current"] = "start"
    snapshot: Stamp | None = None
    idempotency_key: str = Field(min_length=1, max_length=100)
    source_run_id: s.Identifier | None = None

    @model_validator(mode="after")
    def scope(self):
        if self.mode == "account":
            if (
                self.plan_id
                or self.version
                or self.candidate_version
                or self.draft_spec
                or self.origin != "start"
                or bool(self.snapshot) == bool(self.source_run_id)
            ):
                raise ValueError("联合演练需要账户快照或原报告")
            return self
        if sum(bool(x) for x in (self.plan_id, self.draft_spec, self.source_run_id)) != 1 or bool(
            self.plan_id
        ) != bool(self.version):
            raise ValueError("请选择一个计划版本、草稿或原报告")
        if self.candidate_version and (self.mode == "check" or self.origin != "current"):
            raise ValueError("候选版本仅适用于当前状态演练")
        if self.source_run_id and (self.mode == "check" or self.snapshot or self.origin != "start"):
            raise ValueError("复现只接受原报告和对应模拟模式")
        if self.snapshot and self.origin != "current":
            raise ValueError("只有当前状态验证才能指定快照")
        if self.origin == "current" and (not self.plan_id or not self.snapshot):
            raise ValueError("从当前状态验证需要快照标识")
        return self


class Query(Input):
    account_id: s.Identifier
    run_id: s.Identifier
    scenario: str | None = Field(None, max_length=12)
    offset: int = Field(0, ge=0)


class Listing(Input):
    account_id: s.Identifier
    plan_id: s.Identifier | None = None
    offset: int = Field(0, ge=0)


def authorize(db, ctx, account_id, cap):
    if ctx is not MOBILE:
        from ..mcp.adapter import reauthorize

        reauthorize(db, ctx, cap)
    return service.account_unlocked(db, account_id, ctx, allow_unknown=True)


def summary(job):
    expired = job.status in ("queued", "running") and job.updated_at < now_ms() - 180000
    return dict(
        run_id=job.id,
        replay_available=bool(
            job.frozen
            and job.created_at > now_ms() - retention.INPUT_TTL
            and job.report.get("build") == build_info.read()
        ),
        status="failed" if expired else job.status,
        **({"error": "验证超时或服务中断，请重试"} if expired else {}),
        plan_id=job.plan_id,
        created_at=job.created_at,
        mode=job.mode,
        **{k: v for k, v in job.report.items() if k != "cases"},
    )


def public(job, query):
    result = summary(job)
    cases = job.report.get("cases", [])
    result["cases"] = [{k: v for k, v in c.items() if k != "evidence"} for c in cases]
    if query.scenario:
        selected = next((c for c in cases if c["code"] == query.scenario), None)
        if selected is None:
            fail("NOT_FOUND", "场景不可用")
        evidence = selected["evidence"]
        if job.created_at <= now_ms() - retention.TRACE_TTL:
            result["trace_expired"] = True
            evidence = []
        if evidence and job.frozen.get("bars"):
            frozen = job.frozen
            source = frozen["spec"]["steps"][0]["condition"]["signal"]
            result["chart"] = dict(
                bars=frozen["bars"][-128:],
                points=source["points"],
                frame=source["timeframe"],
                digits=frozen["contract"].get("digits", 5),
                start=frozen["at"],
            )

        result.update(
            evidence=evidence[query.offset : query.offset + 20],
            next_offset=query.offset + 20 if len(evidence) > query.offset + 20 else None,
        )
    return result


def visible(job, account_id, ctx):
    if (
        not job
        or job.account_id != account_id
        or (not job.plan_id and job.mode != "account" and job.owner != ctx.agent_id)
    ):
        fail("NOT_FOUND", "报告不可用")
    return job


def read(ctx, q):
    with transaction() as db:
        authorize(db, ctx, q.account_id, GET)
        return public(visible(db.get(m.Validation, q.run_id), q.account_id, ctx), q)


def listing(ctx, q):
    with transaction() as db:
        authorize(db, ctx, q.account_id, LIST)
        table = m.Validation
        stmt = select(table).where(
            table.account_id == q.account_id,
            (table.owner == ctx.agent_id) | table.plan_id.is_not(None) | (table.mode == "account"),
        )
        if q.plan_id:
            stmt = stmt.where(table.plan_id == q.plan_id)
        rows = db.scalars(
            stmt.order_by(table.created_at.desc(), table.id.desc()).offset(q.offset).limit(21)
        ).all()
        return dict(
            items=[summary(row) for row in rows[:20]],
            next_offset=q.offset + 20 if len(rows) > 20 else None,
        )


def execute_job(ident, *, ctx):
    with transaction() as db:
        row = db.get(m.Validation, ident, with_for_update=True)
        if not row or row.status != "queued":
            return
        try:
            require_developer(ctx, row.mode)
            authorize(
                db,
                ctx,
                row.account_id,
                REPLAY if row.mode in ("investigate", "historical") else SUBMIT,
            )
        except CapabilityError:
            row.status = "failed"
            row.report = {**row.report, "error": "执行前账户授权已变化"}
            row.frozen = {}
            return
        row.status = "running"
        row.updated_at = now_ms()
        replay = {"historical": history.HISTORY, "investigate": history.FACTS}.get(row.mode)
        joint = row.mode == "account"
        fault = row.mode == "fault"
        frozen = row.frozen
    try:
        from .faults import FAULTS
        from .joint import DIRECTORY

        directory = DIRECTORY if joint else SCENARIOS | FAULTS if fault else QUICK
        if replay:
            directory = replay
        if frozen["missing"]:
            from .verdict import missing_report

            result = missing_report(directory, frozen)
        else:
            result = execute(
                dict(
                    action="replay" if replay else "joint" if joint else "quick",
                    frozen=frozen,
                    fault=fault,
                )
            )
        if [c["code"] for c in result.get("cases", [])] != list(directory):
            raise ValueError("Missing evidence")
        state = "completed"
    except Busy as e:
        state, result = "failed", dict(error=str(e))
    except subprocess.TimeoutExpired:
        state, result = "failed", dict(error="执行超时，未完成验证")
    except Exception:
        state, result = "failed", dict(error="隔离执行失败，未完成验证")
    with transaction() as db:
        row = db.get(m.Validation, ident, with_for_update=True)
        if row.status == "running":
            try:
                authorize(
                    db,
                    ctx,
                    row.account_id,
                    REPLAY if row.mode in ("investigate", "historical") else SUBMIT,
                )
            except CapabilityError:
                row.frozen = {}
                state, result = "failed", dict(error="执行期间账户授权已变化")
            row.report = {**row.report, **result}
            row.status = state
            row.updated_at = now_ms()


def require_developer(ctx, mode):
    if mode in ("account", "fault"):
        from ..config import settings

        if (
            ctx is MOBILE
            or not settings.oms_development_simulation
            or ctx.agent_id not in settings.oms_simulation_agents
        ):
            fail("FORBIDDEN", "异常与联合演练仅限获授权的开发工具")


def submit(ctx, q):
    require_developer(ctx, q.mode)
    key = digest(q.model_dump(mode="json"))
    table = m.Validation
    stmt = select(table).where(
        table.account_id == q.account_id,
        table.owner == ctx.agent_id,
        table.request_key == q.idempotency_key,
    )
    for attempt in range(2):
        try:
            with transaction() as db:
                if db.get_bind().dialect.name == "postgresql":
                    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                acct = authorize(
                    db, ctx, q.account_id, REPLAY if isinstance(q, history.Replay) else SUBMIT
                )
                if q.mode != "check" and (prior := db.scalar(stmt)):
                    if prior.intent != key:
                        fail("IDEMPOTENCY_CONFLICT", "原请求参数不同")
                    return summary(prior)
                if q.source_run_id:
                    original = visible(db.get(table, q.source_run_id), q.account_id, ctx)
                    if (
                        not original.frozen
                        or original.created_at <= now_ms() - retention.INPUT_TTL
                        or original.report.get("build") != build_info.read()
                        or q.mode != original.mode
                    ):
                        fail("NOT_FOUND", "原输入或程序版本不可用")
                    data = original.frozen
                elif isinstance(q, history.Replay):
                    data = jsonable_encoder(history.freeze_replay(db, acct, q))
                elif q.mode == "account":
                    from .joint import capture_account

                    data = jsonable_encoder(capture_account(db, acct, q))
                else:
                    data = jsonable_encoder(freeze(db, acct, q))
                if q.mode == "check":
                    return data["check"]
                if len(json.dumps(data)) > 2 * 1024**2:
                    fail("LIMIT", "冻结输入超出容量")
                now = now_ms()
                retention.admit(db, now)
                retention.collect(db, now)
                db.execute(
                    update(table)
                    .where(table.status.in_(["queued", "running"]), table.updated_at < now - 180000)
                    .values(status="failed", updated_at=now)
                )
                if db.scalar(
                    select(table.id).where(
                        table.account_id == acct.id, table.status.in_(["queued", "running"])
                    )
                ):
                    fail("BUSY", "此账户已有验证在运行")
                if db.scalar(
                    select(table.id)
                    .where(table.status.in_(["queued", "running"]))
                    .offset(1)
                    .limit(1)
                ):
                    fail("BUSY", "验证队列已满，请稍后重试")
                report = {
                    k: data[k] for k in ("check", "origin", "version", "digest", "at", "missing")
                }
                report.update(
                    {
                        k: data[k]
                        for k in (
                            "candidate_version",
                            "affected",
                            "excluded_pending",
                            "coverage",
                            "until",
                            "coverage_window",
                            "versions",
                            "assignments",
                        )
                        if k in data
                    }
                )
                report.update(
                    build=build_info.read(),
                    scenario_version="R5",
                    broker_version=1,
                    assumptions=[
                        "模拟开市",
                        "固定起始点差",
                        "零通信延迟",
                        "共享账户额度" if q.mode == "account" else "其他计划占用冻结",
                    ],
                )
                if isinstance(q, history.Replay):
                    report["assumptions"] = (
                        ["按原始事件观测时间复查，不补追"]
                        if q.mode == "investigate"
                        else ["指定版本推演，分钟柱不证明成交"]
                    )
                job = table(
                    account_id=q.account_id,
                    owner=ctx.agent_id,
                    request_key=q.idempotency_key,
                    intent=key,
                    plan_id=data["plan_id"],
                    mode=q.mode,
                    status="queued",
                    frozen=data,
                    report=report,
                )
                db.add(job)
                db.flush()
                result = summary(job)
                db.add(
                    Audit(
                        kind="oms_validation",
                        details=dict(subject=ctx.agent_id, mode=q.mode, run=job.id),
                    )
                )
            POOL.submit(partial(execute_job, ctx=ctx), result["run_id"])
            return result
        except IntegrityError:
            if attempt:
                fail("BUSY", "验证任务冲突，请刷新")


READ = frozenset({"trading:read", "trading:validate"})
SUBMIT = Capability(
    "trading_validate_plan",
    "Check or validate an authorized plan in isolation.",
    Request,
    Record,
    READ,
    "write",
    submit,
)
REPLAY = Capability(
    "trading_replay_plan",
    "Review recorded events or historical price coverage.",
    history.Replay,
    Record,
    READ,
    "write",
    submit,
)
GET = Capability(
    "trading_get_validation",
    "Read a validation and paginated scenario evidence.",
    Query,
    Record,
    READ,
    "read",
    read,
)
LIST = Capability(
    "trading_list_validations",
    "List authorized validation summaries.",
    Listing,
    Record,
    READ,
    "read",
    listing,
)


def browser(fn, q):
    try:
        return fn(MOBILE, q)
    except CapabilityError as e:
        raise HTTPException(
            {"FORBIDDEN": 403, "NOT_FOUND": 404}.get(e.code, 409), e.result()
        ) from None


def mount(routes):
    @routes.post("/validations/replay", status_code=202)
    def replay(q: history.Replay):
        return browser(submit, q)

    @routes.post("/validations")
    def validate(q: Request, response: Response):
        response.status_code = 200 if q.mode == "check" else 202
        return browser(submit, q)

    @routes.get("/validations")
    def validations(
        account_id: s.Identifier,
        plan_id: s.Identifier | None = None,
        offset: int = Parameter(0, ge=0),
    ):
        return browser(listing, Listing(account_id=account_id, plan_id=plan_id, offset=offset))

    @routes.get("/validations/{run_id}")
    def validation(
        run_id: s.Identifier,
        account_id: s.Identifier,
        scenario: str | None = Parameter(None, max_length=12),
        offset: int = Parameter(0, ge=0),
    ):
        return browser(
            read, Query(run_id=run_id, account_id=account_id, scenario=scenario, offset=offset)
        )
