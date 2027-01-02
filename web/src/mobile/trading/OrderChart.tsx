import { useTradingEnvironment } from "./environment";
import {useTradingSnapshot} from "./tradingSnapshots";
import { useEffect, useState } from "react";
import { ChartCandlestick } from "lucide-react";
import { Button } from "../components/ui/button";
import { useOverlayActive } from "../WatchOverlays";
import { displayTime } from "../displayTime";
import { useEntryBars } from "./planBars";
import type { PlanBar } from "./PlanCandleChart";
import type { ArchivedTrade } from "./ArchivePanel";
import type { Account, Order, CaptureSource } from "./trading";
import type { Level, PriceAction, ApplyPick } from "./chartData";
import TradeChartPage from "./TradeChartPage";

type Props = {
  symbol: string;
  online: boolean;
  source?: CaptureSource;
  levels: Level[];
  context: string;
  side?: string;
  tick?: string;
  referencePrice?: number;
  actions?: PriceAction[];
  apply?: ApplyPick;
  trade?: ArchivedTrade;
  ticket?: string;
  disabled?: boolean;
};
function OpenChart({ p, close }: { p: Props; close: () => void }) {
  const { readBars, api, now: businessNow } = useTradingEnvironment();
  const [data, setData] = useState<{
    bars: PlanBar[];
    source: CaptureSource;
  }>();
  const [failure, error] = useState("");
  const [attempt, retry] = useState(0);
  const active = useOverlayActive();
  const trade = p.trade,
    chart = trade?.chart;
  const replayKey=trade&&chart?.revision_id?JSON.stringify(["replay-chart",trade.account_id,chart.symbol,chart.revision_id,chart.open_ms,chart.close_ms]):"";
  const {value:replay,store}=useTradingSnapshot<{bars:PlanBar[];source:CaptureSource}>(replayKey);
  const opened = !trade && p.ticket ? p.levels.find((l) => l.at)?.at : undefined;
  const live = useEntryBars(trade ? undefined : p.source, "H4", opened, p.online, {snapshot:!!p.ticket});
  useEffect(() => {
    if (!trade && live.bars?.length && p.source) setData({ bars: live.bars, source: p.source });
  }, [live.bars, !!trade]);
  useEffect(() => {
    if (!trade || !active || !p.online) return;
    error("");
    const controller = new AbortController(),
      signal = controller.signal;
    async function fetchBars() {
      let source: CaptureSource;
      const ticker = chart?.symbol;
      if (trade && ticker?.startsWith("MWC:")) {
        const id = ticker.slice(4);
        const detail = chart?.revision_id
          ? { active_revision_id: chart.revision_id }
          : await api<{ active_revision_id: string }>(
              "/market-data/composites/" + encodeURIComponent(id),
              undefined,
              signal,
            );
        if (!detail.active_revision_id) throw Error();
        source = {
          composite_id: id,
          revision_id: detail.active_revision_id,
          calendar: "",
        };
      } else throw Error();
      const frame = { ...source, timeframe: "H4" };
      const before = chart?.close_ms ? Math.min(businessNow(), chart.close_ms + 4 * 3600000 * 6) : businessNow();
      let bars = await readBars(frame, before, signal);
      while (chart?.open_ms && bars.length && bars[0].start > chart.open_ms && !signal.aborted) {
        const older = await readBars(frame, bars[0].start, signal);
        if (!older.length || older[0].start >= bars[0].start) break;
        bars = older.concat(bars);
      }
      if (!signal.aborted) {
        if (!bars.length) error("没有对应的已收盘 K 线");
        else {store?.put(replayKey,{bars,source},"chart");setData({ bars, source });}
      }
    }
    void fetchBars().catch(() => {
      if (!signal.aborted) error("行情读取失败");
    });
    return () => controller.abort();
  }, [
    chart?.revision_id,
    !!trade,
    chart?.symbol,
    chart?.open_ms,
    chart?.close_ms,
    p.online,
    attempt,
    active,
  ]);
  const problem = live.empty ? "暂无已确认 K 线" : live.failed ? "行情读取失败" : failure;
  const preview=!trade && !live.bars?.length && live.previous?.length && p.source;
  if(!data&&replay)return <TradeChartPage {...p} frame="H4" bars={replay.bars} source={replay.source}
    online={false} apply={undefined} actions={undefined} close={close} caption="上次记录" />;
  if(preview)return <TradeChartPage {...p} frame="H4" bars={live.previous!} source={preview}
    online={false} apply={undefined} actions={undefined} close={close} caption="上次记录" />;
  if (!data)
    return (
      <div role="status" className="trade-load">
        {problem || (!p.online ? "离线" : "正在读取 H4…")}
        {problem && (
          <Button
            type="button"
            variant="plain"
            onClick={() => {
              error("");
              if (trade) retry((n) => n + 1);
              else live.retry();
            }}
          >
            重试
          </Button>
        )}
        <Button type="button" variant="plain" onClick={close}>
          取消
        </Button>
      </div>
    );
  return (
    <TradeChartPage
      {...p}
      frame="H4"
      bars={trade ? data.bars : (live.bars ?? [])}
      source={data.source}
      close={close}
      caption={p.ticket ? "#" + p.ticket : "看图周期"}
      info={
        live.failed || live.empty ? (
          <button type="button" onClick={live.retry}>
            {problem} · 重试
          </button>
        ) : trade ? (
          p.levels.map((l) => (
            <span key={l.label}>
              {l.label} {displayTime(l.at, true)}
              {data.bars.some((b) => b.start <= l.at! && l.at! < b.end && !b.session_conflict)
                ? ""
                : " · 无对应收盘柱"}
            </span>
          ))
        ) : p.ticket ? (
          opened ? (
            <span>
              开仓 {displayTime(opened, true)}
              {data.bars.some((b) => b.start <= opened && opened < b.end && !b.session_conflict)
                ? ""
                : " · 无对应收盘柱"}
            </span>
          ) : (
            "订单价格参考 · 未标记成交时间"
          )
        ) : (
          "仅填写止损或止盈"
        )
      }
    />
  );
}

export function ChartTrigger(p: Props) {
  const [key, show] = useState("");
  const direct = !!p.actions;
  useEffect(() => {
    if (p.disabled || key !== p.context) show("");
  }, [p.disabled, p.context, key]);
  const available = p.trade
    ? p.trade.chart?.symbol?.startsWith("MWC:")
    : p.source?.revision_id && !p.source.composite_id.startsWith("mt4-btc:");
  if (!available) return p.trade ? <small>无可核对的自建复盘行情</small> : null;
  if (key === p.context && !p.disabled) return <OpenChart p={p} close={() => show("")} />;
  return (
    <Button
      type="button"
      className="trade-trigger"
      disabled={p.disabled || !p.online}
      variant={direct ? "plain" : "outline"}
      aria-label={direct ? "图表取价" : p.trade ? "K 线复盘" : "查看订单价位"}
      onClick={() => show(p.context)}
    >
      <ChartCandlestick size={19} />
      {direct ? null : p.trade ? "K 线复盘" : "查看订单价位"}
    </Button>
  );
}
function ReplayTrigger({ trade, online }: { trade: ArchivedTrade; online: boolean }) {
  const chart = trade.chart;
  if (trade.kind !== "closed" || chart?.reason) return null;
  if (
    !chart?.open_ms ||
    !chart.close_ms ||
    chart.close_ms < chart.open_ms ||
    !Number(trade.open_price) ||
    !Number(trade.close_price)
  )
    return <small>缺少可定位的成交时间或价格</small>;
  const context = JSON.stringify([
    trade.account_id,
    trade.id,
    trade.ticket,
    chart.symbol,
    chart.open_ms,
    chart.close_ms,
  ]);
  return (
    <ChartTrigger
      key={context}
      context={context}
      online={online}
      ticket={trade.ticket}
      symbol={trade.symbol}
      trade={trade}
      side={trade.side}
      levels={[
        {
          price: Number(trade.open_price),
          at: chart.open_ms,
          label: "开仓",
          color: "accent",
        },
        {
          price: Number(trade.close_price),
          at: chart.close_ms,
          label: "平仓",
          color: "muted",
        },
      ]}
    />
  );
}
export function TicketChart({ account, order, online }: { account: Account; order: Order; online: boolean }) {
  const symbol = order.symbol;
  const source = account.exit_sources?.[symbol] ?? account.capture_sources?.[symbol];
  const context = JSON.stringify([
    account.id,
    symbol,
    order.ticket,
    order.replay_open_ms,
    source?.composite_id,
    source?.revision_id,
  ]);
  return (
    <ChartTrigger
      key={context}
      context={context}
      symbol={symbol}
      online={online}
      ticket={order.ticket}
      source={source}
      tick={account.snapshot.instruments?.find((r) => r.symbol === symbol)?.tick_size}
      levels={[
        {
          label: order.status === "pending" ? "挂单" : "开仓",
          price: +order.open_price,
          at: order.status === "position" ? order.replay_open_ms : undefined,
          color: "accent",
        },
        { label: "止损", price: +order.sl, color: "down" },
        { label: "止盈", price: +order.tp, color: "up" },
      ]}
    />
  );
}

export function ReplayChart({
  trade,
  online,
  openChart,
}: {
  trade: ArchivedTrade;
  online: boolean;
  openChart(t: ArchivedTrade): void;
}) {
  const { api } = useTradingEnvironment();
  const [source, setSource] = useState("");
  const [zone, setZone] = useState("");
  const [choice, setChoice] = useState<ArchivedTrade>();
  const [failed, fail] = useState(false);
  const [attempt, retry] = useState(0);
  const { id, account_id, ticket } = trade;
  const options = trade.chart?.options;
  const needsZone = trade.chart?.needs_zone;
  const ready = !!(options || needsZone) && (!options || !!source) && (!needsZone || !!zone);
  useEffect(() => {
    if (!ready || !online || !account_id) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ id, account_id });
    if (source) params.set("replay_source", source);
    if (zone) params.set("replay_zone", zone);
    fail(false);
    void api<ArchivedTrade>("/trading/archive/detail?" + params, undefined, controller.signal)
      .then((value) => {
        if (value.account_id !== account_id || value.id !== id || value.ticket !== ticket) throw Error();
        if (!controller.signal.aborted) setChoice(value);
      })
      .catch(() => {
        if (!controller.signal.aborted) fail(true);
      });
    return () => controller.abort();
  }, [id, account_id, ticket, ready, source, zone, online, attempt]);
  const current = ready ? choice : trade;
  const chart = current?.chart;
  return (
    <>
      {options && (
        <select
          className="replay-select"
          aria-label="复盘行情"
          value={source}
          onChange={(e) => {
            setChoice(undefined);
            setSource(e.target.value);
          }}
        >
          <option value="">选择复盘行情</option>
          {options.map((o) => (
            <option key={o.id} value={o.id}>
              {o.label}
            </option>
          ))}
        </select>
      )}
      {needsZone && (
        <select
          className="replay-select"
          aria-label="券商时区"
          value={zone}
          onChange={(e) => {
            setChoice(undefined);
            setZone(e.target.value);
          }}
        >
          <option value="">券商时区 · 仅本次复盘</option>
          {[
            "UTC",
            ...((
              Intl as typeof Intl & {
                supportedValuesOf?(key: string): string[];
              }
            ).supportedValuesOf?.("timeZone") ?? ["Europe/Riga", "Asia/Shanghai", "America/New_York"]),
          ].map((z) => (
            <option key={z}>{z}</option>
          ))}
        </select>
      )}
      {ready && failed ? (
        <Button onClick={() => retry((n) => n + 1)}>读取失败 · 重试</Button>
      ) : current ? (
        <>
          <ReplayTrigger trade={current} online={online} />
          {chart?.reason ? (
            <p className="trading-empty">{chart.reason}</p>
          ) : (
            <Button
              variant="outline"
              disabled={!online || !chart?.symbol || !current.open_price || !current.close_price}
              onClick={() => openChart({...current,replay:{source,zone}})}
            >
              查看成交图表
            </Button>
          )}
        </>
      ) : (
        <small>{online ? "核对成交时间…" : "离线"}</small>
      )}
    </>
  );
}
