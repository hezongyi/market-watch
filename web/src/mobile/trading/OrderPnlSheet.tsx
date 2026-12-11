import { useRef, useState, type CSSProperties } from "react";
import { Info, LayoutGrid, PanelsTopLeft } from "lucide-react";
import MobileSheet from "../MobileSheet";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Button } from "../components/ui/button";
import { Profit } from "./TradingOrderList";
import { money } from "./format";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import type { Order } from "./trading";

const preference = "mw-order-pnl-layout";
export default function OrderPnlSheet({open, close, orders, complete, snapshotComplete, outdated, observedAt, error, retry, currency, selected, select}: {
  open: boolean; close(): void; orders: Order[]; complete: boolean; snapshotComplete?: boolean;
  outdated: boolean; observedAt?: number | null; error: string; retry(): void; currency: string;
  selected: string; select(symbol: string): void;
}) {
  const [area, setArea] = useState(() => {try {return localStorage.getItem(preference) === "area";} catch {return false;}});
  const [help, setHelp] = useState(false);
  const stable = useRef<string[]>([]), wasOpen = useRef(false);
  const summary = summarizePnl(orders);
  const groups = summary.groups.filter(group => group.positions);
  const sorted = [...groups].sort((a, b) => {
    const av = a.value < 0n ? -a.value : a.value, bv = b.value < 0n ? -b.value : b.value;
    return av === bv ? a.symbol.localeCompare(b.symbol) : av > bv ? -1 : 1;
  });
  if (open && !wasOpen.current) stable.current = [];
  wasOpen.current = open;
  for (const group of sorted) if (!stable.current.includes(group.symbol)) stable.current.push(group.symbol);
  groups.sort((a,b) => stable.current.indexOf(a.symbol) - stable.current.indexOf(b.symbol));
  const pendingOnly = summary.groups.filter(group => !group.positions);
  const noKnownPnl = summary.positions > 0 && summary.positions === summary.missing;
  const max = Math.max(1, ...groups.map(group => Number(group.value < 0n ? -group.value : group.value)));
  const tile = (group: typeof groups[number]) => <button type="button" className="order-pnl-tile" key={group.symbol} data-symbol={group.symbol}
          data-tone={group.missing ? "unknown" : group.value > 0n ? "gain" : group.value < 0n ? "loss" : "neutral"}
          style={{"--pnl-span": 4 + Math.round(Number(group.value < 0n ? -group.value : group.value) / max * 6)} as CSSProperties}
          aria-pressed={selected === group.symbol} aria-label={`筛选 ${group.symbol} 的持仓和挂单`}
          onClick={() => select(group.symbol)}>
          <strong>{group.symbol}</strong><b data-wide={money(pnlDecimal(group.value)).length > 10 || undefined}>{group.missing ? "盈亏待补齐" : <Profit value={pnlDecimal(group.value)} />}</b><small>{group.positions} 笔持仓{group.pending ? ` · ${group.pending} 笔挂单` : ""}</small>
        </button>;
  return <MobileSheet title="盈亏分布" open={open} close={close} headerActions={<>
    <HeaderIconButton icon={area ? LayoutGrid : PanelsTopLeft} label={area ? "切换为等宽色块" : "切换为面积热力图"} onClick={() => {
      setArea(!area); try {localStorage.setItem(preference, area ? "grid" : "area");} catch { /* Optional display preference. */ }
    }} />
    <HeaderIconButton icon={Info} label="盈亏计算说明" aria-expanded={help} onClick={() => setHelp(!help)} />
  </>}>
    <div className="order-pnl">
      {help && <p className="order-pnl-info">仅统计当前账户持仓。净浮盈亏包含交易浮盈亏、已知佣金和隔夜费，不预估平仓费用。挂单不计盈亏。面积仅大致体现盈亏大小，优先保留可读尺寸，不代表仓位或止损风险。点击品种可临时筛选订单页的持仓和挂单；本图始终显示整个账户。</p>}
      <div className="order-pnl-total"><div className="order-pnl-label"><span>{summary.missing || !snapshotComplete ? "已读取净浮盈亏" : "持仓净浮盈亏"}</span><span>{currency}</span></div>
        <strong>{complete ? <Profit value={noKnownPnl ? undefined : pnlDecimal(summary.total)} /> : "统计中…"}</strong>
        {complete && <div className="order-pnl-split"><div><span>盈利持仓</span><b><Profit value={noKnownPnl ? undefined : pnlDecimal(summary.gain)} /></b></div><div><span>亏损持仓</span><b><Profit value={noKnownPnl ? undefined : pnlDecimal(summary.loss)} /></b></div></div>}
      </div>
      {(!complete || outdated || !snapshotComplete || summary.missing > 0) && <p className="order-pnl-note" role="status">{!complete ? "正在读取全部订单" : summary.missing ? `${summary.missing} 笔持仓盈亏未知，未计入合计` : !snapshotComplete ? "券商快照尚不完整" : "显示最后一次完整统计"}</p>}
      {error && <p className="order-pnl-note" role="status">{error} <Button variant="ghost" onClick={retry}>重试</Button></p>}
      <div className="order-pnl-heading"><span>按品种汇总</span><small>{groups.length} 个品种 · {summary.positions} 笔持仓</small></div>
      <div className="order-pnl-grid" data-layout={area ? "area" : "grid"}>
        {groups.map(tile)}
      </div>
      {!groups.length && <p className="trading-empty">{complete ? "暂无持仓" : "尚未读完订单"}</p>}
      {pendingOnly.length > 0 && <div className="order-pnl-pending"><span>仅有挂单</span>{pendingOnly.map(group => <Button variant="outline" key={group.symbol} aria-pressed={selected === group.symbol} onClick={() => select(group.symbol)}>{group.symbol} · {group.pending} 笔</Button>)}</div>}
      <p className="order-pnl-note">点击品种，筛选持仓与挂单{observedAt ? ` · ${new Date(observedAt).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}` : ""}</p>
    </div>
  </MobileSheet>;
}
