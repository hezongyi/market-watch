import { PnlTiles, PnlTotals, useDistributionView } from "./PnlDistribution";
import { useRef } from "react";
import MobileSheet from "../MobileSheet";
import { Button } from "../components/ui/button";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import type { Order } from "./trading";

const preference = "mw-order-pnl-layout";
export default function OrderPnlSheet({open, close, orders, complete, snapshotComplete, outdated, observedAt, error, retry, currency, selected, select}: {
  open: boolean; close(): void; orders: Order[]; complete: boolean; snapshotComplete?: boolean;
  outdated: boolean; observedAt?: number | null; error: string; retry(): void; currency: string;
  selected: string; select(symbol: string): void;
}) {
  const {area,help,actions}=useDistributionView(preference);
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
  return <MobileSheet title="盈亏分布" open={open} close={close} headerActions={actions}>
    <div className="order-pnl">
      {help && <p className="order-pnl-info">仅统计当前账户持仓。净浮盈亏包含交易浮盈亏、已知佣金和隔夜费，不预估平仓费用。挂单不计盈亏。面积仅大致体现盈亏大小，优先保留可读尺寸，不代表仓位或止损风险。点击品种可临时筛选订单页的持仓和挂单；本图始终显示整个账户。</p>}
      <PnlTotals label={summary.missing || !snapshotComplete ? "已读取净浮盈亏" : "持仓净浮盈亏"}
        currency={currency} positions pending={!complete} total={noKnownPnl?undefined:pnlDecimal(summary.total)}
        gain={noKnownPnl?undefined:pnlDecimal(summary.gain)} loss={noKnownPnl?undefined:pnlDecimal(summary.loss)}/>
      {(!complete || outdated || !snapshotComplete || summary.missing > 0) && <p className="order-pnl-note" role="status">{!complete ? "正在读取全部订单" : summary.missing ? `${summary.missing} 笔持仓盈亏未知，未计入合计` : !snapshotComplete ? "券商快照尚不完整" : "显示最后一次完整统计"}</p>}
      {error && <p className="order-pnl-note" role="status">{error} <Button variant="ghost" onClick={retry}>重试</Button></p>}
      <PnlTiles area={area} selected={selected} select={select} count={summary.positions+" 笔持仓"}
        tiles={groups.map(g=>({symbol:g.symbol,value:pnlDecimal(g.value),unknown:!!g.missing,
          description:g.positions+" 笔持仓"+(g.pending?" · "+g.pending+" 笔挂单":"")}))}/>
      {!groups.length && <p className="trading-empty">{complete ? "暂无持仓" : "尚未读完订单"}</p>}
      {pendingOnly.length > 0 && <div className="order-pnl-pending"><span>仅有挂单</span>{pendingOnly.map(group => <Button variant="outline" key={group.symbol} aria-pressed={selected === group.symbol} onClick={() => select(group.symbol)}>{group.symbol} · {group.pending} 笔</Button>)}</div>}
      <p className="order-pnl-note">点击品种，筛选持仓与挂单{observedAt ? ` · ${new Date(observedAt).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}` : ""}</p>
    </div>
  </MobileSheet>;
}
