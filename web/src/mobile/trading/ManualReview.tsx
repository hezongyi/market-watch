import type { ManualImpact } from "./trading";

export default function ManualReview({review}:{review?:ManualImpact}) {
  if(!review?.manual_impacts?.length)return null;
  return <section className="trading-review" role="status"><strong>本次操作对托管的影响</strong>
    {review.manual_impacts.map(i=><div key={i.step_id}>
      <p>#{i.ticket} · {i.manager_title} · v{i.version}</p>
      {i.skipped.length ? <p>成交后停用 {i.skipped.filter(r=>r.module==="exit").length} 条退出、
        {i.skipped.filter(r=>r.module==="add").length} 条加仓规则。若需继续执行，请重新审阅余仓。</p>:
        <p>该单原有管理规则保留，后续依据券商确认结果执行。</p>}
    </div>)}
  </section>;
}
