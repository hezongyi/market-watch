import { phases, type ExitProgress } from "./trading";
import { price } from "./format";

export default function ExitReceipts({items}:{items:ExitProgress[]}) {
  return <dl className="plan-sheet-facts">{items.map(t=><div key={t.ticket}>
    <dt>#{t.ticket} · {price(t.close_lots??t.lots)} 手</dt>
    <dd>{t.confirmed?"已确认":t.state==="closed"?"已平仓":!t.state||t.state==="unsent"?"未发送":phases[t.state]??"待核对"}
      {t.command_id && <details><summary>指令编号</summary><small className="trading-hash">{t.command_id}</small></details>}</dd>
  </div>)}</dl>;
}
