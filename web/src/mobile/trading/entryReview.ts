import { useTradingEnvironment } from "./environment";
import { reasons } from "./planPresentation";
import { displayDecimal, money } from "./format";
import { useEffect, useState } from "react";
import { displayTime } from "../displayTime";
import type { trading } from "./trading";

export function entryEstimate(preview: Awaited<ReturnType<typeof trading.previewEntry>>, requested?:number) {
  const first = preview.steps?.[0];
  const dynamic = first?.estimated_at;
  const unavailable = first?.estimate_unavailable;
  return [
    first?.allocation?.length ? `实际 ${first.allocation.length} 份 · ${first.allocation.join(" + ")} 手${requested && requested>first.allocation.length?" · 总量不足请求份数":""}` : undefined,
    first?.trend?.history_gaps?.length ? `按有效柱投影，历史缺口 ${first.trend.history_gaps.length} 处，最近一次截至 ${displayTime(first.trend.history_gaps.at(-1)![1],true)}，缺口内行情未知` : undefined,
    first?.trend && `投影 ${first.trend.line} + (${first.trend.offset}) → 目标 ${first.trend.price} · 参考收盘 ${displayTime(first.trend.reference_end,true)}`,
    first?.trend && first.stop && `止损 ${first.stop} · 预计费用 ${money(first.fee_usd??"0")} USD`,
    first?.stop_evidence?.historical && "历史试算 · 参考柱结束 "+displayTime(first.stop_evidence.end,true)+" · 开市后重算",
    first?.stop_evidence && first.stop && "预计止损 "+first.stop,
    first?.lots && first.worst_risk && `预计 ${displayDecimal(first.lots, 2)} 手 · 风险 ${money(first.worst_risk)} USD`,
    first?.estimate_basis && "按单笔预算试算，执行前复核账户风险",
    preview.deferred_entry ? "批准后等待开市，复核挂价、止损和风险后再挂单" : preview.waiting?.length && (reasons[preview.waiting[0]] ?? "按计划条件审阅，等待交易条件恢复后核验"),
    dynamic && first.reference_end && `参考柱收盘 ${displayTime(first.reference_end,true)}`,
    dynamic && first.worst_risk && `按触发价估算于 ${displayTime(dynamic,true)}，执行时重算`,
    unavailable && (["GROUP_RISK_LIMIT","RISK_LIMIT","ACCOUNT_RISK_LIMIT"].includes(unavailable)
      ? "当前风险额度不足，暂无法入场" : "暂无法估算，执行前将重新核算"),
    preview.next_close && `首次收盘 ${displayTime(preview.next_close,true)}`,
  ].filter(Boolean).join(" · ");
}

export function useEntryRemaining(deadline?: number | null) {
  const { now: businessNow } = useTradingEnvironment();
  const [,refresh] = useState(0);
  useEffect(() => {
    if (!deadline) return;
    let timer: number;
    function sync() {
      clearTimeout(timer);
      refresh(n => n+1);
      const left = Number(deadline) - businessNow();
      if (left > 0) timer = window.setTimeout(sync, (left-1) % (left>60000 ? 60000 : 1000) + 1);
    }
    sync();
    document.addEventListener("visibilitychange", sync);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", sync); };
  },[deadline]);
  if (!deadline) return "";
  const ms = deadline-businessNow();
  if (ms<=0) return "入场已截止";
  if (ms<=60000) return `剩余 ${Math.ceil(ms/1000)} 秒`;
  const minutes = Math.ceil(ms/60000);
  const hours = Math.floor(minutes/60);
  return ["剩余",hours && hours+" 小时",minutes%60 && minutes%60+" 分钟"].filter(Boolean).join(" ");
}
