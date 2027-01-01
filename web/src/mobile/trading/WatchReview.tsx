import { money } from "./format";
import type { trading } from "./trading";

export type EntryQuote = NonNullable<Awaited<ReturnType<typeof trading.previewEntry>>["steps"]>[number];

type Props = {
  symbol:string; side:string; frame:string; sl:string; tp:string; guard?:string;
  notice:string; quote?:EntryQuote;
};

export default function WatchReview({symbol,side,frame,sl,tp,guard,notice,quote}:Props){
  const allocation=quote?.allocation;
  const rows=[
    ["目标试算",quote?.trend?.price??"待核实"],
    ["总手数",quote?.lots ? quote.lots+" 手":"待核实"],
    ["逐票手数",allocation?.length?allocation.join(" / ")+" 手":"待核实"],
    ["固定止损",quote?.stop||sl],
    ["到价保本",guard||"未启用"],
    ["逐票止盈",tp||"未设置"],
  ];
  return <div className="watch-review">
    <section className="watch-pending" aria-label="挂单与保护">
      <strong>{symbol} · {side==="buy"?"做多":"做空"} · {frame}</strong>
      <small>趋势线触价 · 长期有效（GTC）</small>
      <dl>{rows.map(([name,value])=><div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      <small>执行通知 · {notice}</small>
    </section>
    <section className="watch-pending">
      <strong>风险试算</strong>
      <dl>
        <div><dt>预留费用</dt><dd>{quote?.fee_usd?money(quote.fee_usd)+" USD":"待核实"}</dd></div>
        <div><dt>预计风险</dt><dd>{quote?.worst_risk?money(quote.worst_risk)+" USD":"待核实"}</dd></div>
      </dl>
    </section>
  </div>;
}
