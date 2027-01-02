"""Published minute bars for an isolated, cursor-limited practice session."""

from decimal import Decimal

from sqlalchemy import func, select

from .. import storage as st
from ..composite_series import period
from ..trading.domain import fail
from ..trading.models import Simulation
from .history import DAY, prices

FRAMES = ("H1", "H4", "D1")


def catalog(db):
    query = (
        select(st.HistoryVersion, st.MarketDataset.logical_symbol.label("symbol"))
        .join(st.MarketDataset, st.HistoryVersion.dataset_id == st.MarketDataset.id)
        .join(st.Instrument, st.MarketDataset.instrument_id == st.Instrument.id)
        .where(
            # Managed history instruments are created with realtime collection disabled.
            # Access is scoped to public datasets and a still-published version.
            st.MarketDataset.identity["source"].as_string() == st.Instrument.source,
            st.MarketDataset.identity["provider_symbol"].as_string() == st.Instrument.symbol,
            st.MarketDataset.identity["account_scope"].as_string() == "public",
            st.MarketDataset.identity["source"].as_string().in_(["dukascopy", "fxcm"]),
            st.MarketDataset.identity["basis"].as_string() == "bid",
            st.MarketDataset.logical_symbol
            == func.replace(func.replace(st.Instrument.symbol, "/", ""), "_", ""),
            st.MarketDataset.logical_symbol.in_(["EURUSD", "USDCAD"]),
            st.Instrument.calendar == "ny17",
            st.Instrument.basis == "bid",
            st.HistoryVersion.status == "published",
            st.HistoryVersion.published_at.is_not(None),
            st.HistoryVersion.start < st.HistoryVersion.cursor,
        )
        .order_by(st.HistoryVersion.published_at.desc())
    )
    return query


def home(db):
    sources = []
    for v, symbol in db.execute(catalog(db).limit(40)):
        sources.append(
            dict(id=v.id, symbol=symbol, start=v.start, end=min(v.end, v.cursor, st.now_ms()))
        )
    sessions = []
    available = select(st.HistoryVersion.id).where(
        st.HistoryVersion.id.in_(
            catalog(db)
            .with_only_columns(st.HistoryVersion.id, maintain_column_froms=True)
            .order_by(None)
        )
    )
    for item in db.scalars(
        select(Simulation)
        .where(
            Simulation.owner == "practice:mobile",
            Simulation.view["playback"]["source"].as_string().in_(available),
        )
        .order_by(Simulation.updated_at.desc())
        .limit(40)
    ):
        sessions.append(
            dict(item.view["playback"], id=item.id, status=item.status, at=item.view["at"])
        )
    return dict(sources=sources, sessions=sessions)


def verify(db, config):
    version = db.execute(catalog(db).where(st.HistoryVersion.id == config["source"])).first()
    if not version or (config.get("symbol") and config["symbol"] != version[1]):
        fail("NOT_FOUND", "原行情版本不可用，进度保留")
    return version


def prepare(db, q, view):
    p = q.params
    initial = q.action == "create"
    if initial:
        if set(p) == {"parent"} and isinstance(p["parent"], str):
            parent = db.get(Simulation, p["parent"])
            if not parent or parent.owner != "practice:mobile" or parent.status != "ended":
                fail("NOT_FOUND", "只能从已结束的复盘起点重做")
            base = parent.view["playback"]
            config = {k: base[k] for k in ("source", "at", "frame", "balance")}
            config["parent"] = parent.id
            if base.get("allow_gaps"):
                config["allow_gaps"] = True
            if base.get("model"):
                config["model"] = base["model"]
        elif set(p) - {"model", "allow_gaps"} != {"source", "at", "frame", "balance"}:
            fail("INVALID_ARGUMENT", "请选择行情版本、周期、起点和资金")
        else:
            config = dict(p)
        if type(config["balance"]) is not int or not 1 <= config["balance"] <= 10000000:
            fail("INVALID_ARGUMENT", "初始资金须为正整数美元")
        if not isinstance(config["source"], str) or type(config["at"]) is not int:
            fail("INVALID_ARGUMENT", "历史来源或时间无效")
    else:
        config = dict(view["playback"])
    v, symbol = verify(db, config)
    from .minute_model import MODEL

    if "allow_gaps" in config and (config["allow_gaps"] is not True or not config.get("model")):
        fail("INVALID_ARGUMENT", "仅交易思路演练支持缺口续播")
    if "model" in config and (config["model"] != MODEL or symbol != "EURUSD"):
        fail("INVALID_ARGUMENT", "此行情缺少可用的演练合约与换汇模型")
    if config.get("blocked") and q.action == "advance":
        fail("INVALID_ARGUMENT", "顺序无法判断，请结束复盘或从起点重做")
    config.update(symbol=symbol, end=min(v.end, v.cursor, st.now_ms()))
    if q.action == "advance":
        if p.get("unit") not in FRAMES:
            fail("INVALID_ARGUMENT", "请选择推进周期")
        config["frame"] = p["unit"]
    if q.action in ("advance", "pause") and "layout" in p:
        config.update(layout(view, p["layout"]))
    if config["frame"] not in FRAMES:
        fail("INVALID_ARGUMENT", "不支持的复盘周期")
    if not initial and q.action != "advance":
        return config, None
    at = config["at"] if initial else period(view["at"], config["frame"], "ny17")[1]
    if at <= v.start or at > config["end"] or at % 60000:
        fail("INVALID_ARGUMENT", "超过已发布的分钟行情范围，进度保留")
    left = max(v.start, at - 28 * DAY) if initial else view["at"]
    bars = prices(db, v, left, at)
    if initial and not bars:
        fail("INVALID_ARGUMENT", "起点前四周无可用分钟柱")
    if initial and config.get("model") and bars[-1]["end"] != at:
        fail("INVALID_ARGUMENT", "请选择有已确认分钟收盘价的起点")
    config["precision"] = "M1 Bid"
    config["last_bar"] = bars[-1]["end"] if bars else config.get("last_bar")
    return config, dict(
        at=at,
        bars=bars,
        symbol=symbol,
        balance=config["balance"],
        model=config.get("model"),
        allow_gaps=config.get("allow_gaps", False),
    )


def load_prefix(tape, page, *, prune=True):
    tape.advance(page["at"])
    minutes = tape.minutes.setdefault(page["symbol"], {})
    for bar in page["bars"]:
        if bar["end"] > tape.at or bar["start"] in minutes:
            raise ValueError("Unexpected future or repeated bar")
        minutes[bar["start"]] = {
            k: Decimal(v) if k in ("open", "high", "low", "close") else v for k, v in bar.items()
        }
    if not prune:
        return
    for t in list(minutes):
        if t < tape.at - 42 * DAY:
            del minutes[t]


def layout(view, params):
    from ..trading.schemas import ExitLinePoint

    try:
        frame = params["frame"]
        tab = params["tab"]
        if frame not in FRAMES or tab not in ("overview", "plans", "orders", "events"):
            raise ValueError
        lines = {}
        for key, points in params["lines"].items():
            if key not in FRAMES or len(points) > 2:
                raise ValueError
            valid = {
                b["start"]
                for b in view["bars"][key]
                if b.get("complete") and b["end"] <= view["at"]
            }
            existing = view["playback"].get("lines", {}).get(key, [])
            valid.update(pt["start"] for pt in existing)
            anchors = [ExitLinePoint.model_validate(pt) for pt in points]
            if any(pt.start not in valid or Decimal(pt.price) <= 0 for pt in anchors):
                raise ValueError
            lines[key] = [pt.model_dump(mode="json") for pt in anchors]
        return dict(frame=frame, tab=tab, lines=lines)
    except (ValueError, KeyError, TypeError, AttributeError):
        fail("INVALID_ARGUMENT", "仅可保存游标前已确认的历史锚点")
