import { TriangleAlert } from "lucide-react";
import { displayDecimal } from "./format";
import type { ManualImpact, Order } from "./trading";

export function requiresImpactCheck(review?:ManualImpact) {
  return !!review?.manual_impacts?.some(i=>i.skipped.length);
}

export default function ManualReview({review,order,lots,checked,acknowledge,locked}:{
  review?:ManualImpact;order?:Order;lots?:string;checked:boolean;acknowledge(value:boolean):void;locked:boolean;
}) {
  if(!review?.manual_impacts?.length)return null;
  const changed=requiresImpactCheck(review);
  const remaining=order&&lots?Number(order.lots)-Number(lots):NaN;
  return <section className="manual-review">
    <div className="manual-notice" role="status">
    <strong><TriangleAlert size={17}/>本次操作对托管的影响</strong>
    {review.manual_impacts.map(i=><div key={i.step_id}>
      <p>#{i.ticket} · {i.manager_title} · v{i.version}</p>
      {i.skipped.length ? <p>成交后停用 {i.skipped.filter(r=>r.module==="exit").length} 条退出、
        {i.skipped.filter(r=>r.module==="add").length} 条加仓规则。若需继续执行，请重新审阅余仓。</p>:
        <p>该单原有管理规则保留，后续依据券商确认结果执行。</p>}
    </div>)}
    </div>
    {remaining>=0 && lots && <dl>
      <div><dt>本次平仓</dt><dd>{displayDecimal(lots,2)} 手</dd></div>
      <div><dt>预计剩余</dt><dd>{displayDecimal(remaining.toFixed(10),2)} 手</dd></div>
    </dl>}
    {changed && <label>已核对计划影响<input type="checkbox" checked={checked} disabled={locked}
      onChange={e=>acknowledge(e.target.checked)}/></label>}
  </section>;
}
