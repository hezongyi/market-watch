from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading.entry_signal import capture_levels, confirmed, freeze, market_terms, threshold

RULE = {"tick_size": "0.00001"}
BAR = dict(start=100, end=200, complete=True, source_confirmed=True, high="1.07800", low="1.07500", close="1.07420")


def test_capture_offsets_mirror_and_round_outward():
    sell = capture_levels(BAR, "0.002", "sell", RULE)
    buy = capture_levels(BAR, "0.002", "buy", RULE)
    assert Decimal(sell["entry"]) == Decimal(buy["initial_sl"]) == Decimal("1.07440")
    assert Decimal(sell["initial_sl"]) == Decimal(buy["entry"]) == Decimal("1.07860")
    assert threshold("1.075", "above", RULE, atr="0.00201", multiplier="0.3") == "1.07561"
    assert threshold("1.075", "below", RULE, atr="0.00201", multiplier="0.3") == "1.07439"


def test_strict_levels_and_relative_cross():
    assert not confirmed("1", "1", "above")
    assert not confirmed("1", "1", "below")
    assert confirmed("1.01", "1", "above")
    assert confirmed("1.01", "1", "above", previous="1.02", prior_level="1.02")
    assert not confirmed("1.01", "1", "above", previous="1.02", prior_level="1.01")


def test_deadlines_and_chase():
    def signal(started, cutoff):
        return freeze(BAR, "1.07440", "below", "0.002", started=started, cutoff=cutoff, window_ms=300000)

    assert not signal(200, 201)
    assert not signal(199, 200)
    assert signal(199, 201)["execution_deadline"] == 201
    frozen = signal(199, 400000)
    assert frozen["execution_deadline"] == 300200
    intent = SimpleNamespace(order_type="sell", max_deviation="0.00020")
    def terms(bid, at):
        return market_terms(frozen, {"bid": bid}, RULE, intent, "0.3", at)
    assert terms("1.07400", 200)["max_deviation"] == "0.00020"
    assert terms("1.07370", 300199)["max_deviation"] == "0.00010"
    with pytest.raises(CapabilityError):
        terms("1.07350", 201)
    with pytest.raises(CapabilityError):
        terms("1.07400", 300200)


def test_sma_needs_two_shared_values_and_rejects_gaps():
    from alerts.trading.entry_signal import sma_pair

    bars = [dict(BAR, start=i, end=i+1, open=i+1, high=i+1, low=i+1, close=i+1) for i in range(21)]
    with pytest.raises(CapabilityError):
        sma_pair(bars[:20])
    assert sma_pair(bars) == (Decimal("10.5"), Decimal("11.5"))
    bars[-1]["gap_before"] = True
    with pytest.raises(CapabilityError):
        sma_pair(bars)


def test_curve_cross_uses_separate_prior_threshold(monkeypatch):
    from alerts.trading import managed_exit
    from alerts.trading.entry_signal import curve
    from alerts.trading.schemas import PriceSignal

    source = PriceSignal(basis="trend", timeframe="H4", direction="above", composite_id="c",
                         revision_id="rev", calendar="ny17", points=[
                             dict(start=1, field="price", price="1.01"), dict(start=2, field="price", price="1.02")])
    bars = [dict(BAR, start=i, end=i+1, close="1.02" if i == 2 else "1.04") for i in range(1, 4)]
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *args: bars)
    prior, current, baseline, level = curve(None, source, "EURUSD", 4)
    assert baseline == Decimal("1.02") and level == Decimal("1.03")
    assert confirmed(current["close"], level, "above", previous=prior["close"], prior_level=baseline)


@pytest.mark.parametrize("kind,market,sign", [
    ("buy_limit", 12, -1), ("buy_stop", 12, 1), ("sell_limit", 10, 1), ("sell_stop", 10, -1)])
def test_pending_equal_and_passed_require_review(kind, market, sign):
    from alerts.trading.entry_signal import check_pending_side

    quote = dict(bid="10", ask="12", observed_at=100)
    check_pending_side(dict(order_type=kind, price=str(market+sign)), quote, 101)
    for price in (market, market-sign):
        with pytest.raises(CapabilityError) as error:
            check_pending_side(dict(order_type=kind, price=str(price)), quote, 101)
        assert error.value.code == "ENTRY_LEVEL_PASSED"


def test_sma_allowlist_requires_matching_receipt_replay_account_and_revision(database, monkeypatch):
    from alerts import storage
    from alerts.trading.entry_signal import indicator_admission, indicators

    monkeypatch.setattr(storage, "now_ms", lambda: 100)
    demo = SimpleNamespace(id="demo", identity={"environment": "demo"})
    live = SimpleNamespace(id="live", identity={"environment": "live"})
    selected = {"USDCAD": {"revision_id": "rev"}}
    with database.begin() as db:
        key = "entry-indicator:sma20_v1:demo:rev:USDCAD:M1"
        row = storage.Preference(key=key, value={"replay": {"bars": 101}, "acceptance_until": 101})
        db.add(row)
        db.flush()
        assert indicators(db, demo, selected) == {"USDCAD": []}
        assert indicator_admission(db, demo, "rev", "USDCAD", "M1", acceptance=True)
        assert not indicator_admission(db, live, "rev", "USDCAD", "M1", acceptance=True)
        monkeypatch.setattr(storage, "now_ms", lambda: 101)
        assert not indicator_admission(db, demo, "rev", "USDCAD", "M1", acceptance=True)
        row.value = {**row.value, "verified": True}
        db.flush()
        assert not indicator_admission(db, demo, "rev", "USDCAD", "M1")
        row.value = {**row.value, "receipt": {"ticket": "fixture"}}
        db.flush()
        assert indicators(db, demo, selected) == {"USDCAD": ["M1"]}
        assert indicators(db, live, selected) == {"USDCAD": []}
        assert not indicator_admission(db, demo, "changed", "USDCAD", "M1")
        assert not indicator_admission(db, demo, "rev", "USDCAD", "H4")


@pytest.mark.parametrize("side,field,market", [("buy", "bid", "1.12"), ("sell", "ask", "1.08")])
def test_bound_r_uses_approved_source_without_fallback(monkeypatch, side, field, market):
    from alerts.trading import market_basis
    from alerts.trading.position_watch import level_observation
    from alerts.trading.schemas import MarketBinding

    order = dict(order_type=side, open_price="1.10", sl="1.10", risk_sl="1.09" if side == "buy" else "1.11")
    legacy = {field: "1.10", "observed_at": 100}
    c = SimpleNamespace(market=None, kind="at_or_above", source="mt4_r_v1", threshold="2")
    step = SimpleNamespace(condition=c, intent=SimpleNamespace(symbol="EURUSD"))
    assert not level_observation(order, market_basis.level_quote(None, None, step, legacy, 100), c)
    c.market = MarketBinding(composite_id="c", revision_id="rev", calendar="ny17", history_version_id="h")
    monkeypatch.setattr(market_basis, "reference_quote", lambda *_: {
        field: market, "observed_at": 100, "revision_id": "rev"})
    result = level_observation(order, market_basis.level_quote(None, None, step, legacy, 100), c)
    assert result["price"] == "2" and result["quote_side"] == field and result["revision_id"] == "rev"

    def unavailable(*args):
        raise CapabilityError("ANALYSIS_INPUT_PENDING", "waiting")

    monkeypatch.setattr(market_basis, "reference_quote", unavailable)
    with pytest.raises(CapabilityError) as blocked:
        market_basis.level_quote(None, None, step, legacy, 100)
    assert blocked.value.code == "QUOTE_STALE"


def test_capture_rechecks_both_sides_of_reference_when_close_is_unchanged(monkeypatch):
    from alerts.trading import inputs
    from alerts.trading.entry_signal import verify_capture_reference

    reference = dict(history_revision=7, atr="0.001", bar=dict(start=1, low="1.07", high="1.08"))
    current = dict(reference, bar=dict(reference["bar"], high="1.0800"))
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda *args, **kwargs: current)
    verify_capture_reference(None, None, {"source": reference}, 100)
    current["bar"]["high"] = "1.09"
    with pytest.raises(CapabilityError) as error:
        verify_capture_reference(None, None, {"source": reference}, 100)
    assert error.value.code == "SOURCE_BINDING_CHANGED"


def test_long_trend_uses_trading_bar_indices_across_weekend(monkeypatch):
    from alerts.trading import entry_signal, managed_exit
    from alerts.trading.schemas import PriceSignal

    step = 4 * 3600000
    bars = []
    for index in range(520):
        start = (index + 1 + (12 if index >= 8 else 0)) * step
        bars.append(dict(BAR, start=start, end=start+step, high=str(Decimal("1.09981")+index*Decimal("0.00001"))))
    source = PriceSignal(basis="trend", timeframe="H4", direction="above", composite_id="c",
                         revision_id="rev", calendar="ny17", points=[
                             dict(start=bars[i]["start"], field="high", price=bars[i]["high"]) for i in (0, 509)])
    pages = []

    def candles(db, source, symbol, at, count, *, before=None):
        pages.append(before)
        return [b for b in bars if b["end"] <= (before or at)][-count:]

    monkeypatch.setattr(managed_exit, "candles", candles)
    monkeypatch.setattr(entry_signal, "periods", lambda *_: iter(()))
    _, _, prior, current = entry_signal.curve(None, source, "EURUSD", bars[-1]["end"])
    assert pages == [None, bars[8]["start"]]
    assert prior.quantize(Decimal("0.00001")) == Decimal("1.10499")
    assert current.quantize(Decimal("0.00001")) == Decimal("1.10500")
    monkeypatch.setattr(entry_signal, "periods", lambda *_: iter([(9*step, 10*step)]))
    with pytest.raises(CapabilityError) as missing:
        entry_signal.curve(None, source, "EURUSD", bars[-1]["end"])
    assert missing.value.code == "ANALYSIS_INPUT_PENDING"


def test_sma_equal_close_does_not_cross_by_float_noise():
    from alerts.trading.entry_signal import sma_pair

    bars = [dict(BAR, start=i, end=i+1, open=1, high=1.002, low=.999, close=1 if i else 1.001)
            for i in range(21)]
    previous, current = sma_pair(bars)
    assert current == 1
    assert not confirmed("1", current, "above", previous="1", prior_level=previous)


@pytest.mark.parametrize("side,base,shifted", [("sell","1.07500","1.07399"),("buy","1.07800","1.07901")])
def test_capture_entry_buffer_independent_of_legacy_stop(side, base, shifted):
    from alerts.trading.schemas import CandleCapture
    source = dict(composite_id="test", revision_id="rev", timeframe="H4", calendar="ny17", max_chase_atr="0.3")
    old = CandleCapture(**source)
    assert "entry_offset_v1" not in old.model_dump()
    default = capture_levels(BAR, "0.001", side, RULE)
    for option, expected in [({"enabled":False},base), ({"enabled":True,"period":20,"multiplier":"0.5"},shifted)]:
        binding = CandleCapture(**source,entry_offset_v1=option)
        result = capture_levels(BAR,"0.001",side,RULE,offset=binding.entry_offset_v1,offset_atr="0.00201")
        assert result == dict(default, entry=expected)
    for bad in [dict(enabled=False,period=7), dict(enabled=True,period=201,multiplier="1"),
                dict(enabled=True,period=20,multiplier="0")]:
        with pytest.raises(ValueError):
            CandleCapture(**source,entry_offset_v1=bad)


def test_capture_evidence_allows_later_run_but_not_same_bar_revision():
    from alerts.trading.entry_signal import check_capture_evidence
    evidence = dict(algorithm="wilder", run_id="a", input_revision=1, period=20, end=10, candle_digest="x")
    prior = dict(offset_atr="0.010", offset_evidence=evidence)
    current = dict(offset_atr="0.01", offset_evidence=dict(evidence, run_id="b", input_revision=2))
    check_capture_evidence(prior, current)
    for changed in [{},dict(current,offset_atr="0.011"),dict(current,offset_evidence=dict(evidence,candle_digest="y"))]:
        with pytest.raises(CapabilityError):
            check_capture_evidence(prior, changed)


def test_trend_preview_checks_account_contract_bars_and_calendar(monkeypatch):
    from alerts.trading import managed_exit, market_basis
    from alerts.trading.schemas import TrendPreview

    binding=dict(composite_id="c",revision_id="r",calendar="ny17")
    account=SimpleNamespace(identity={"environment":"demo"},snapshot={
        "instruments":[{"symbol":"EURUSD","tick_size":"0.00001"}]})
    bars=[dict(BAR,start=t,end=t+1,open="1.076",close="1.076") for t in (1,2,15,16)]
    query=TrendPreview(account_id="a",symbol="EURUSD",module="entry",timeframe="H4",**binding,
        points=[dict(start=1,price="1.075",field="low"),dict(start=15,price="1.077",field="price")],
        latest=16,count=4,tick="0.00001",ohlc=[[bars[i][k] for k in ("open","high","low","close")] for i in (0,2)])
    monkeypatch.setattr(market_basis,"sources",lambda *_:{"EURUSD":binding})
    monkeypatch.setattr(managed_exit,"candles_covering",lambda *_:bars)
    monkeypatch.setattr(managed_exit,"scheduled_bars",lambda *_:iter(()))
    def verify(**changes):
        return managed_exit.preview_trend(None,account,query.model_copy(update=changes),17)
    for name in ("entry","exit","protection","add"):
        assert Decimal(verify(module=name)["value"])==Decimal("1.078")
    for change in [dict(count=5),dict(latest=15),dict(calendar="utc0"),dict(revision_id="other"),
                   dict(module="add",timeframe="H1"),dict(tick="0.01")]:
        with pytest.raises(CapabilityError):
            verify(**change)
    account.identity["environment"]="live"
    with pytest.raises(CapabilityError):
        verify(timeframe="M1")
    for price in ("1.077001","0","-1","0.00001"):
        with pytest.raises(CapabilityError):
            verify(points=[query.points[0],query.points[1].model_copy(update={"price":price})])
    for key,value in [("session_conflict",True),("complete",False),("source_confirmed",False),("open","1.077")]:
        old=bars[2]
        bars[2]={**old,key:value}
        with pytest.raises(CapabilityError):
            verify()
        bars[2]=old
    monkeypatch.setattr(managed_exit,"scheduled_bars",lambda *_:iter([(3,4)]))
    assert verify()["count"] == 4
    with pytest.raises(CapabilityError) as err:
        managed_exit.trend_window(None, query, bars, query.points, 17)
    assert err.value.code=="ANALYSIS_INPUT_PENDING"


def test_sparse_trend_uses_confirmed_observations_without_weakening_execution(monkeypatch):
    from alerts.trading import managed_exit

    width = 14_400_000
    bars = [dict(BAR, start=i*width, end=(i+1)*width, time_closed=True, complete=False,
                 observed_minutes=n, open="1.076", close="1.076") for i,n in enumerate((91,52,45,239))]
    points = [SimpleNamespace(start=bars[i]["start"], field="low", price="1.075") for i in (0,2)]
    source = SimpleNamespace(timeframe="H4", calendar="ny17")
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter(()))
    at = bars[-1]["end"]
    for drawing in (True,False):
        rows, value = managed_exit.trend_window(None, source, bars, points, at, drawing=drawing)
        assert len(rows) == 4 and value == Decimal("1.075")
    with pytest.raises(CapabilityError):
        managed_exit.latest_complete_bar(None, source, bars, at)
    for change in (dict(observed_minutes=0), dict(time_closed=False), dict(session_conflict=True),
                   dict(source_confirmed=False), dict(end=at+1)):
        with pytest.raises(CapabilityError):
            managed_exit.trend_window(None, source, bars[:-1]+[{**bars[-1],**change}], points, at, drawing=True)


def test_entry_review_uses_confirmed_h4_without_authorizing_sparse_capture(monkeypatch):
    from alerts.trading import entry_signal, managed_exit
    source = SimpleNamespace(timeframe="H4", calendar="ny17")
    at = 14_400_000
    bar = dict(BAR, start=0, end=at, complete=False, time_closed=True, observed_minutes=232)
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter(()))
    assert managed_exit.review_reference(None, source, [bar], 0, at) == (bar, bar)
    args = bar, "0.001", "sell", {"tick_size": "0.00001"}
    assert Decimal(entry_signal.capture_levels(*args, estimate_at=at)["entry"]) == Decimal("1.07470")
    with pytest.raises(CapabilityError):
        entry_signal.capture_levels(*args)
    for change in (dict(observed_minutes=0), dict(source_confirmed=False), dict(session_conflict=True)):
        with pytest.raises(CapabilityError):
            managed_exit.review_reference(None, source, [{**bar, **change}], 0, at)
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter([(at, at*2)]))
    with pytest.raises(CapabilityError):
        managed_exit.review_reference(None, source, [bar], 0, at*2)


def test_entry_review_projects_over_observed_history_and_checks_latest(monkeypatch):
    from alerts.trading import managed_exit, order_target
    width = 14400000
    bars = [dict(BAR, start=i*width, end=(i+1)*width, time_closed=True,
                 complete=False, observed_minutes=232) for i in (0, 15, 16)]
    points = [SimpleNamespace(start=b["start"], price="1.075", field="low") for b in bars[:2]]
    source = SimpleNamespace(points=points, timeframe="H4", calendar="ny17", quality=None,
                             composite_id="feed", revision_id="rev")
    step = SimpleNamespace(condition=SimpleNamespace(signal=source, managed_exit=None),
                           module="entry", intent=SimpleNamespace(symbol="EURUSD"))
    spec = SimpleNamespace(steps=[step])
    monkeypatch.setattr(order_target, "contract", lambda *_: {"tick_size":"0.00001"})
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *_: bars)
    monkeypatch.setattr(managed_exit, "scheduled_bars",
                        lambda db, src, start, end: iter([(start,end)] if start < end else []))
    monkeypatch.setattr("alerts.composite_series.period", lambda at, *_: (at, at+width))
    managed_exit.verify_plan_trends(None, None, spec, 17*width)
    with pytest.raises(CapabilityError):
        managed_exit.verify_plan_trends(None, None, spec, 18*width)


@pytest.mark.parametrize("direction,prior,latest", [
    ("above", "1.10300", "1.10600"),
    ("below", "1.09900", "1.09800"),
])
def test_dynamic_trend_uses_each_closes_own_atr(monkeypatch, direction, prior, latest):
    from alerts.trading import entry_signal, inputs, managed_exit
    from alerts.trading.schemas import PriceSignal

    width = 14400000
    rows = [dict(BAR, start=i*width, end=(i+1)*width, complete=False, time_closed=True,
                 observed_minutes=232, low="1.090", high="1.110", close="1.102") for i in range(3)]
    source = PriceSignal(basis="trend", composite_id="c", revision_id="r", calendar="ny17",
                         timeframe="H4", direction=direction, multiplier="0.5", offset_atr_period=20,
                         points=[dict(start=0, field="price", price="1.10000"),
                                 dict(start=width, field="price", price="1.10100")])
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *_: rows)

    def sample(db, binding, start, *, at, atr_period):
        assert atr_period == 20
        return dict(bar=rows[start//width], atr="0.004" if start == width else "0.008")

    monkeypatch.setattr(inputs, "candle_capture_bar", sample)
    args = None, source, "EURUSD", width*3, width*3+1000, {"tick_size":"0.00001"}
    assert entry_signal.trend_cross(*args)[2:] == (Decimal(prior), Decimal(latest))
    plain = source.model_copy(update={"multiplier": None, "offset_atr_period": None})
    assert entry_signal.trend_cross(None, plain, *args[2:])[2:] == (Decimal("1.101"), Decimal("1.102"))
    rows[-1]["session_conflict"] = True
    with pytest.raises(CapabilityError):
        entry_signal.trend_cross(*args)
