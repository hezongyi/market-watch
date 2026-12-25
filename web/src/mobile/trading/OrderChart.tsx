import { useEffect, useState } from "react";
import { ChartCandlestick } from "lucide-react";
import { api } from "../../api";
import { Button } from "../components/ui/button";
import { useOverlayActive } from "../WatchOverlays";
import { displayTime } from "../displayTime";
import { readBars } from "./planBars";
import type { PlanBar } from "./PlanCandleChart";
import type { ArchivedTrade } from "./ArchivePanel";
import type { Account, Order, CaptureSource } from "./trading";
import type { Level, PriceAction, PriceField } from "./chartData";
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
  apply?: (key: PriceField, price: string) => void;
  trade?: ArchivedTrade;
  ticket?: string;
  disabled?: boolean;
};
function OpenChart({ p, close }: { p: Props; close: () => void }) {
  const [data, setData] = useState<{ bars: PlanBar[]; source: CaptureSource }>();
  const [failure, error] = useState("");
  const [attempt, retry] = useState(0);
  const active = useOverlayActive();
  const trade = p.trade,
    chart = trade?.chart;
  const { composite_id, revision_id, calendar } = p.source ?? {};
  useEffect(() => {
    if (!active || !p.online) return;
    error("");
    const controller = new AbortController(),
      signal = controller.signal;
    async function fetchBars() {
      let source: CaptureSource;
      const ticker = chart?.symbol;
      if (trade && ticker?.startsWith("MWC:")) {
        const id = ticker.slice(4);
        const detail = await api<{ active_revision_id: string }>(
          "/market-data/composites/" + encodeURIComponent(id),
          undefined,
          signal,
        );
        if (!detail.active_revision_id) throw Error();
        source = { composite_id: id, revision_id: detail.active_revision_id, calendar: "" };
      } else if (!trade && composite_id && revision_id && calendar)
        source = { composite_id, revision_id, calendar };
      else throw Error();
      const frame = { ...source, timeframe: "H4" };
      const before = chart?.close_ms ? Math.min(Date.now(), chart.close_ms + 4 * 3600000 * 6) : Date.now();
      let bars = await readBars(frame, before, signal);
      while (chart?.open_ms && bars.length && bars[0].start > chart.open_ms && !signal.aborted) {
        const older = await readBars(frame, bars[0].start, signal);
        if (!older.length || older[0].start >= bars[0].start) break;
        bars = older.concat(bars);
      }
      if (!signal.aborted) {
        if (!bars.length) error("没有对应的已收盘 K 线");
        else setData({ bars, source });
      }
    }
    void fetchBars().catch(() => {
      if (!signal.aborted) error("行情读取失败");
    });
    return () => controller.abort();
  }, [
    composite_id,
    revision_id,
    calendar,
    !!trade,
    chart?.symbol,
    chart?.open_ms,
    chart?.close_ms,
    p.online,
    attempt,
    active,
  ]);
  if (!data)
    return (
      <div role="status" className="trade-load">
        {failure || (!p.online ? "离线" : "正在读取 H4…")}
        {failure && (
          <Button
            type="button"
            variant="plain"
            onClick={() => {
              error("");
              retry((n) => n + 1);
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
      bars={data.bars}
      source={data.source}
      close={close}
      caption={p.ticket ? "#" + p.ticket : "看图周期"}
      info={
        trade
          ? p.levels.map((l) => (
              <span key={l.label}>
                {l.label} {displayTime(l.at, true)}
                {data.bars.some((b) => b.start <= l.at! && l.at! < b.end && !b.session_conflict)
                  ? ""
                  : " · 无对应收盘柱"}
              </span>
            ))
          : p.ticket
            ? "订单价格参考 · 未标记成交时间"
            : "仅填写止损或止盈"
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
export function ReplayChart({ trade, online }: { trade: ArchivedTrade; online: boolean }) {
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
        { price: Number(trade.open_price), at: chart.open_ms, label: "开仓", color: "accent" },
        { price: Number(trade.close_price), at: chart.close_ms, label: "平仓", color: "muted" },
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
        { label: order.status === "pending" ? "挂单" : "开仓", price: +order.open_price, color: "accent" },
        { label: "止损", price: +order.sl, color: "down" },
        { label: "止盈", price: +order.tp, color: "up" },
      ]}
    />
  );
}
