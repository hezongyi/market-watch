import type { AmendmentReview } from "./trading";

export type ExitQueue = AmendmentReview["exit_queue"];

export default function ExitQueueReview({queue}:{queue:ExitQueue}) {
  if (!queue?.rules.length) return null;
  return <details>
    <summary>同轮最多 {queue.maximum} 条平仓指令{queue.remaining_portions!=null && " · 剩 "+queue.remaining_portions+" 份"}
      {queue.maximum>1 && " · 排队可能超窗"}</summary>
    {queue.rules.map((r,i)=><p key={r.step_id}>规则 {i+1} · {r.source==="clock"?"指定时间":r.source==="broker_snapshot"?"券商快照":"自建行情"}
      {" · "+r.targets+" 笔 · 前序最多 "+r.ahead+" 条 · 本轮最多 "+r.commands+" 条"}
      <br/>窗口 {r.seconds} 秒（默认 {r.default_seconds} 秒）
      {r.commands>0 && r.seconds<r.suggested_seconds && <><br/>建议审阅 {r.suggested_seconds} 秒窗口，当前授权不会自动延长</>}
      <br/>最大点差 {r.max_spread} · 允许偏离 {r.max_deviation}</p>)}
  </details>;
}
