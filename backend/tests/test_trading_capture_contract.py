"""Backward compatibility of signed captures, editor-only drafts and template rebinding."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import api, revisions, templates
from alerts.trading.domain import digest
from alerts.trading.entry_signal import summary
from alerts.trading.schemas import CandleCapture, EntryDraft, PlanSpec
from pydantic import ValidationError


def capture_example(version, explicit=False):
    data = dict(title="H4 capture", expires_at=1_855_000_000_000, entry_deadline=1_850_000_000_000,
        max_account_risk_usd="50", steps=[dict(id="entry",
            condition=dict(kind="candle_capture", source="candle_capture_v1",
                capture=dict(composite_id="eur", revision_id="revision", calendar="ny17",
                    timeframe="H4", max_chase_atr="0.3")),
            intent=dict(action="open", symbol="EURUSD", rule_version="v1", order_type="sell_stop",
                lots="0.10", sizing="risk_budget_usd_v1", entry_policy=f"candle_capture_v{version}",
                max_spread="0.00030", max_deviation="0.00020", max_loss_usd="10"))])
    if version == 2:
        data.update(schema_version=2)
        data["steps"][0]["module"] = "entry"
    if explicit:
        data["steps"][0]["condition"]["capture"].update(period=14,multiplier="0.3")
    return data


# Frozen with the unmodified e3edc59e serializers, not derived from the code under test.
@pytest.mark.parametrize("version, explicit, signature, expected", [
    (1, False, "aa013f788d32878be788a042b786a2fd1eaf87c14c83ea2c55e0204d63a77f07",
     "efa4be2aab7462fb02f8390e593fecec02bc8ea088bd850166b3cbd842e58248"),
    (1, True, "aa013f788d32878be788a042b786a2fd1eaf87c14c83ea2c55e0204d63a77f07",
     "ce7954bc1bff2c06f2616fce2867be64ed942ff67c9b3d69bf9d60ea6860faf8"),
    (2, False, "bd5060ba476a4248cb64d16d7406d2d1016692ecb4351d7c4f0771f291d84dc7",
     "ef4959a2b0a2af60f392dc53d9381818bab24e5cdf22a6aa1f0acef463ab7a0d"),
    (2, True, "bd5060ba476a4248cb64d16d7406d2d1016692ecb4351d7c4f0771f291d84dc7",
     "8e71d3819c68398dd4c669da717387f51724d0ff7ca616f3da0a553bc347bd7e"),
])
def test_capture_contract_unchanged(version, explicit, signature, expected):
    data = capture_example(version, explicit)
    model = PlanSpec.model_validate(data)
    recipe = templates.recipe(model, ["entry"]) if version == 2 else None
    assert revisions.signature(model.steps[0]) == signature
    assert digest([model.model_dump(exclude_unset=True), recipe, summary(data)]) == expected
    assert "entry_offset_v1" not in model.model_dump_json()


@pytest.mark.parametrize("period", [2, 200])
def test_capture_accepts_period_endpoints_without_replacing_atr14(period):
    source = capture_example(2)["steps"][0]["condition"]["capture"]
    offset = dict(enabled=True, period=period, multiplier="0.5")
    capture = CandleCapture(**source, entry_offset_v1=offset)
    assert capture.model_dump()["entry_offset_v1"] == offset
    assert (capture.period, capture.multiplier, capture.max_chase_atr) == (14, "0.3", "0.3")


@pytest.mark.parametrize("changes", [
    dict(period=1), dict(period=201), dict(period=14.5), dict(period="14"),
    dict(multiplier="0"), dict(multiplier="-0.3"), dict(multiplier="NaN"),
    dict(multiplier="0.12345678901"), dict(enabled=False),
])
def test_capture_rejects_invalid_offsets_instead_of_neutralizing_them(changes):
    source = capture_example(2)["steps"][0]["condition"]["capture"]
    offset = dict(enabled=True, period=14, multiplier="0.3")
    with pytest.raises(ValidationError):
        CandleCapture(**source, entry_offset_v1={**offset, **changes})


def test_capture_offset_source_capabilities():
    source = capture_example(2)["steps"][0]["condition"]["capture"]
    m1 = dict(source, timeframe="M1")
    supported = dict(enabled=True, period=14, multiplier="0.5")
    custom = dict(supported, period=20)
    assert CandleCapture(**m1, entry_offset_v1=supported).entry_offset_v1.period == 14
    with pytest.raises(ValidationError, match="ATR14"):
        CandleCapture(**m1, entry_offset_v1=custom)
    btc = dict(source, composite_id="mt4-btc:demo")
    assert "entry_offset_v1" not in CandleCapture(**btc).model_dump()
    for offset in (custom, dict(enabled=False)):
        with pytest.raises(ValidationError, match="原回撤参数"):
            CandleCapture(**btc, entry_offset_v1=offset)


def legacy_writer(model):
    ctx = SimpleNamespace(opening_v3=True, opening_v2=True, entry_v2=True, exit_v2=True,
        workflow=True, scale_v1=True, entry_editor=True, candle_stop_v1=True, capture_offset=False)
    check = api.compatible_entry(ctx, lambda db, acct, q: True)
    request = SimpleNamespace(spec=model)
    with pytest.raises(CapabilityError) as exc:
        check(None, None, request)
    assert exc.value.code == "CLIENT_UPDATE_REQUIRED"
    ctx.capture_offset = True
    assert check(None, None, request)


def form(**kw):
    return EntryDraft(symbol="EURUSD", side="sell", mode="capture", timeframe="H4", pendingKind="auto",
                      compare="", onClose=False, offset=False, protectFill=False, budget=True, showTp=False,
                      target="", sl="", tp="", lots="0.1", loss="10", spread="", deviation="", chase="0.3",
                      multiplier="0.3", atrPeriod="14", hours="1", days="7", points=[], **kw)


@pytest.mark.parametrize("offset", [dict(enabled=False), dict(enabled=True, period=20, multiplier="0.5")])
def test_offset_contract_and_recipe(offset):
    data = capture_example(2)
    data["steps"][0]["condition"]["capture"]["entry_offset_v1"] = offset
    spec = PlanSpec.model_validate(data)
    legacy_writer(spec)
    body = templates.recipe(spec, ["entry"])
    shape = body["steps"][0]["condition"]["entry_shape"]
    assert shape["entry_offset_v1"] == offset
    assert not {"revision_id", "composite_id", "history_revision", "bar", "atr"} & shape.keys()
    data["steps"][0]["condition"]["capture"]["revision_id"] = "next-source"
    rebound = PlanSpec.model_validate(data)
    templates.verify_instance(body, rebound.steps)
    prior = PlanSpec.model_validate(capture_example(2))
    assert revisions.signature(spec.steps[0]) != revisions.signature(prior.steps[0])
    with pytest.raises(CapabilityError) as exc:
        templates.verify_instance(body, prior.steps)
    assert exc.value.code == "TEMPLATE_INCOMPLETE"
    recipe = dict(template_id="original", name="H4", version=1, body=body)
    draft = form(recipe=recipe, rules=[])
    assert draft.recipe == recipe
    legacy_writer(SimpleNamespace(model_dump=lambda: dict(steps=[], entry_draft_v1=draft.model_dump())))
    data = capture_example(1)
    data["steps"][0]["condition"]["capture"]["entry_offset_v1"] = offset
    with pytest.raises(ValidationError):
        PlanSpec.model_validate(data)


@pytest.mark.parametrize("frame", ["H1", "M1"])
def test_guard_draft_old_writer_requires_upgrade(frame):
    guard = dict(action="trail", managed_kind="protection_v1", managed_exit=dict(
        protection=dict(mode="candle", once_at=1, atr="0.3"),
        candle=dict(composite_id="eur", revision_id="v1", timeframe=frame, calendar="ny17")))
    draft = form(rules=[guard])
    legacy_writer(SimpleNamespace(model_dump=lambda: dict(steps=[], entry_draft_v1=draft.model_dump())))
    legacy_writer(SimpleNamespace(model_dump=lambda: dict(steps=[], management_rules={"rules": [guard]})))
    body = templates.recipe(PlanSpec.model_validate(capture_example(2)), ["entry"])
    step = deepcopy(body["steps"][0])
    step["condition"] = dict(kind="protection_v1", protection_shape=dict(
        protection=guard["managed_exit"]["protection"], timeframe=frame))
    body["steps"] = [step]
    recipe = dict(template_id="original", name=frame, version=1, body=body)
    draft = form(rules=[], recipe=recipe)
    legacy_writer(SimpleNamespace(model_dump=lambda: dict(steps=[], entry_draft_v1=draft.model_dump())))
    step["condition"]["protection_shape"] = ["invalid"]
    with pytest.raises(ValidationError):
        form(rules=[], recipe=recipe)
