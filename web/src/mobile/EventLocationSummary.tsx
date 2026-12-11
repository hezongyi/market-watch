import { RulePrice } from "./RulePrice";
import { displayTime } from "./displayTime";
import { ArrowLeft, ChevronDown, LocateFixed, Eye, EyeOff, SkipForward } from "lucide-react";
import type { AlertChartTarget } from "./alertChartTarget";
import { HeaderIconButton } from "./components/HeaderIconButton";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./components/ui/collapsible";

const periods: Record<string, string> = {"1":"M1","5":"M5","15":"M15","30":"M30","60":"H1","240":"H4","1D":"D1","1W":"W1","1M":"MN"};
const sources: Record<string, string> = {composite:"自建",dukascopy:"Dukas",oanda:"OANDA",fxcm:"FXCM"};

export function EventLocationSummary({target, status, back, locate, latest, markersHidden, toggleMarkers}: {
  target: AlertChartTarget;
  status: {status:string;reason:string;resolution?:string};
  back():void;
  locate():void;
  latest():void;
  markersHidden:boolean;
  toggleMarkers():void;
}) {
  const busy = status.status === "waiting" || status.status === "locating";
  if(target.trade) return <section className="chart-event-summary" aria-label="历史成交位置"><div className="chart-event-heading">
    <HeaderIconButton icon={ArrowLeft} label="返回历史订单" onClick={back}/>
    <div className="chart-event-copy"><strong>{target.summary}</strong>
      <p><span className="trade-location-entry">入场 {target.price}</span> → <span className="trade-location-exit">出场 {target.trade.exit}</span></p>
      <div className="chart-event-meta"><time>{displayTime(target.occurredAtMs, true)}</time><span>{periods[status.resolution || target.resolution] || target.resolution}</span>
        {target.trade.source && <span>{sources[target.trade.source] || target.trade.source.toUpperCase()} 参考行情</span>}</div>
    </div>
    <HeaderIconButton icon={LocateFixed} label={busy ? "定位中" : "重新定位成交"} disabled={busy} aria-pressed={status.status === "located"} onClick={locate}/>
    </div>
    {status.reason && <p className="chart-event-feedback" role="status">{status.reason}</p>}
    </section>;
  return <section className="chart-event-summary" aria-label="触发位置">
    <div className="chart-event-heading">
      <HeaderIconButton icon={ArrowLeft} label="返回触发记录" onClick={back} />
      <div className="chart-event-copy"><strong title={target.summary}>{target.summary}</strong>
        <div className="chart-event-meta"><time dateTime={new Date(target.occurredAtMs).toISOString()}>{displayTime(target.occurredAtMs, true)}</time>
          <span>{periods[target.resolution] || target.resolution} · {target.anchorKind === "evidence-bar" ? "收盘确认" : target.anchorKind === "intrabar-time" ? "盘中触发" : "判定柱待核实"}</span>
          <span className="chart-event-price"><span>触发价</span><RulePrice value={target.price} precision={target.precision} /></span></div>
      </div>
    </div>
    <Collapsible className="chart-event-evidence">
      <div className="chart-event-tools">
        <CollapsibleTrigger className="chart-event-detail-trigger">触发依据<ChevronDown aria-hidden="true" /></CollapsibleTrigger>
        <div className="chart-event-actions">
          <HeaderIconButton icon={LocateFixed} label={busy ? "定位中" : "定位触发"} disabled={busy} aria-pressed={status.status === "located"} onClick={locate} />
          <HeaderIconButton icon={markersHidden ? EyeOff : Eye} label={markersHidden ? "显示触发线和阈值线" : "隐藏触发线和阈值线"} disabled={status.status !== "located"} aria-pressed={!markersHidden} onClick={toggleMarkers} />
          <HeaderIconButton icon={SkipForward} label="查看最新" disabled={busy} onClick={latest} />
        </div>
      </div>
      <CollapsibleContent className="chart-event-detail">
        <dl><div><dt>触发时间</dt><dd>{displayTime(target.occurredAtMs)}</dd></div>
          <div><dt>{target.leftKind === "price" ? "当时阈值" : "指标阈值"}</dt><dd><RulePrice value={target.threshold} precision={target.leftKind === "price" ? target.precision : undefined} threshold /></dd></div>
          {target.leftKind === "indicator" && <div><dt>观察值</dt><dd>{target.observed} · {target.unit}</dd></div>}
          {status.resolution && status.resolution !== target.resolution && <div><dt>当前查看</dt><dd>{periods[status.resolution] || status.resolution} · 标记对应触发时点</dd></div>}
        </dl><p>条件保留触发时记录；历史行情可能有修订。切换周期不会改变原判定依据。</p>
      </CollapsibleContent>
    </Collapsible>
    {status.reason && <p className="chart-event-feedback" role="status">{status.reason}</p>}
  </section>;
}
