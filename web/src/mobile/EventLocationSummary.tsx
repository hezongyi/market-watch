import { ArrowLeft, ChevronDown, LocateFixed } from "lucide-react";
import type { AlertChartTarget } from "./alertChartTarget";
import { HeaderIconButton } from "./components/HeaderIconButton";
import { Button } from "./components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./components/ui/collapsible";

const periods: Record<string, string> = {"1":"M1","5":"M5","15":"M15","30":"M30","60":"H1","240":"H4","1D":"D1","1W":"W1","1M":"MN"};

export function EventLocationSummary({target, status, back, locate, latest}: {
  target: AlertChartTarget;
  status: {status:string;reason:string;resolution?:string};
  back():void;
  locate():void;
  latest():void;
}) {
  const busy = status.status === "waiting" || status.status === "locating";
  return <section className="chart-event-summary" aria-label="触发位置">
    <div className="chart-event-heading">
      <HeaderIconButton icon={ArrowLeft} label="返回触发记录" onClick={back} />
      <div className="chart-event-copy"><strong title={target.summary}>{target.summary}</strong>
        <div className="chart-event-meta"><time dateTime={new Date(target.occurredAtMs).toISOString()}>{new Date(target.occurredAtMs).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false})}</time>
          <span>{periods[target.resolution] || target.resolution} · {target.anchorKind === "evidence-bar" ? "收盘确认" : target.anchorKind === "intrabar-time" ? "盘中触发" : "判定柱待核实"}</span></div>
      </div>
    </div>
    <div className="chart-event-tools">
      <div className="chart-event-price"><span>触发价</span><b>{target.price}</b></div>
      <div className="chart-event-actions">
        <Button variant="ghost" disabled={busy} aria-pressed={status.status === "located"} onClick={locate}><LocateFixed aria-hidden="true" />{busy ? "定位中" : "定位触发"}</Button>
        <Button variant="ghost" disabled={busy} onClick={latest}>查看最新</Button>
      </div>
    </div>
    {status.reason && <p className="chart-event-feedback" role="status">{status.reason}</p>}
    <Collapsible className="chart-event-evidence">
      <CollapsibleTrigger className="chart-event-detail-trigger">触发依据<ChevronDown aria-hidden="true" /></CollapsibleTrigger>
      <CollapsibleContent className="chart-event-detail">
        <dl><div><dt>触发时间</dt><dd>{new Date(target.occurredAtMs).toLocaleString("zh-CN",{hour12:false})}</dd></div>
          <div><dt>{target.leftKind === "price" ? "当时阈值" : "指标阈值"}</dt><dd>{target.threshold}</dd></div>
          {target.leftKind === "indicator" && <div><dt>观察值</dt><dd>{target.observed} · {target.unit}</dd></div>}
          {status.resolution && status.resolution !== target.resolution && <div><dt>当前查看</dt><dd>{periods[status.resolution] || status.resolution} · 标记对应触发时点</dd></div>}
        </dl><p>条件保留触发时记录；历史行情可能有修订。切换周期不会改变原判定依据。</p>
      </CollapsibleContent>
    </Collapsible>
  </section>;
}
