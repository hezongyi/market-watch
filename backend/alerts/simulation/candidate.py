"""Protection-only hypotheses. Never copy a signature or call apply on the source."""

from ..trading import models as m
from ..trading import schemas as s
from ..trading import service
from ..trading.domain import digest, fail
from .example import ACCOUNT


def capture_candidate(db, row, version, data):
    rev = db.get(m.Revision, (row.id, version))
    if (
        not rev
        or row.version != version
        or rev.approved_at
        or version <= row.approved_version
        or rev.account_id != row.account_id
    ):
        fail("VERSION_CONFLICT", "候选保护已变化，请重新审阅")
    spec = s.PlanSpec.model_validate(rev.spec)
    positions = data["current"]["facts"][m.Position.__tablename__]
    active = {p["id"] for p in positions if p["status"] != "closed"}
    if (
        not active
        or set(spec.positions.values()) != active
        or not spec.steps
        or spec.external
        or spec.takeover
        or any(
            step.module != "protection"
            or step.intent.action != "modify"
            or step.intent.position_step not in spec.positions
            or not (step.intent.sl_policy == "entry_break_even_v1" or step.intent.tp)
            for step in spec.steps
        )
    ):
        fail("INVALID_ARGUMENT", "候选必须仅调整当前在管持仓的保本或止盈")
    body = spec.model_dump(mode="json", exclude_unset=True)
    body["title"] = "Protection"
    body.pop("idea", None)
    data["candidate"] = body
    data["candidate_version"] = version
    data["affected"] = len(active)
    data["excluded_pending"] = sum(o["status"] == "pending" for o in data["current"]["orders"])


def preview_candidate(db, data):
    from ..trading.market_inputs import market_inputs

    if market_inputs(db).feed is None:
        raise RuntimeError("Sandbox required")
    acct = service.account(db, ACCOUNT)
    plan = db.get(m.Plan, data["plan_id"])
    # The server already assigned rule IDs on save. Restore that unapproved
    # revision as input and require a new preview and approval inside the copy.
    plan.version = data["candidate_version"]
    draft = m.Revision(
        account_id=ACCOUNT,
        plan_id=plan.id,
        version=plan.version,
        spec=data["candidate"],
        digest=digest(data["candidate"]),
    )
    db.add(draft)
    db.flush()
    review = service.preview(db, acct, plan)
    if review["issues"] or not review.get("watch_protection"):
        fail("REVIEW_CHANGED", "候选保护无法通过副本审阅")
    return s.ApplyPlan(
        account_id=ACCOUNT,
        plan_id=plan.id,
        version=plan.version,
        approved_version=plan.approved_version,
        digest=draft.digest,
        review_digest=review["review_digest"],
        idempotency_key="simulate-apply",
    )


def apply_candidate(db, data):
    request = preview_candidate(db, data)
    service.apply_plan(db, service.account(db, ACCOUNT), request)
