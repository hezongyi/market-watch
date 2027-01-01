import { useState, type ComponentProps } from "react";
import MobileSelect from "../MobileSelect";
import { MobileConfirm } from "../WatchOverlays";
import { decimalPlaces } from "./directOpenSizing";
import EntryChart from "./EntryChart";
import { lineProblem } from "./chartData";
import { trendAt } from "./PlanCandleChart";
import { useEntryBars } from "./planBars";
import TrendLineEditor, { type TrendProps } from "./TrendLineEditor";

export function RuleFrame({ hasLine, segmented, ...props }: ComponentProps<typeof MobileSelect> & { hasLine: boolean; segmented?: boolean }) {
  const [next, setNext] = useState("");
  function choose(frame:string) {
    if(frame===props.value)return;
    if(hasLine)setNext(frame);
    else props.onChange(frame);
  }
  return (
    <>
      {segmented?<div id={props.id} className="watch-frames" role="group" aria-label={props.label}>
        {props.items.map(item=><button key={item.value} type="button" disabled={props.disabled}
          aria-pressed={item.value===props.value} onClick={()=>choose(item.value)}>{item.label}</button>)}
      </div>:<MobileSelect {...props} onChange={choose}/>}
      {next && (
        <MobileConfirm
          title={"切换到 " + next + "？"}
          description={"本规则的 " + props.value + " 锚点将被清空。也可以在趋势线编辑页试选不同周期。"}
          actionLabel="切换并清空"
          destructive
          onClose={() => setNext("")}
          onAccept={() => {
            setNext("");
            props.onChange(next);
          }}
        />
      )}
    </>
  );
}

export default function TrendCard(props: TrendProps & { disabled?: boolean }) {
  const { candle, value, side, symbol, tick, accountId, identity } = props;
  const frame = candle.timeframe;
  const [editing, setEditing] = useState(false);
  const { bars, previous, empty, failed, retry } = useEntryBars(
    candle,
    frame,
    value[0]?.start,
    props.online !== false && !!symbol,
    { keepPreview: true },
  );
  const valid = !!bars?.length && !!tick && value.length === 2 && !lineProblem(bars, value, tick);
  const entry = valid ? trendAt(bars!, value, bars!.length - 1) : undefined;
  const context = JSON.stringify([accountId, symbol, side, identity, candle, props.module, value, tick]);
  return (
    <>
      <EntryChart
        symbol={symbol}
        bars={bars}
        previous={previous}
        side={side}
        source={candle}
        preview={{ entry: entry ?? NaN, digits: decimalPlaces(tick ?? ""), stop: 0, take: 0 }}
        points={value}
        tick={tick}
        online={props.online !== false}
        actions={[]}
        context={context}
        timeframe={frame}
        ruleFrame={frame}
        lineSummary={props.summary}
        empty={empty}
        loadError={failed}
        retry={retry}
        pick={props.disabled || !side || !accountId ? undefined : () => setEditing(true)}
      />
      {editing && (
        <TrendLineEditor
          {...props}
          snapshot={bars ?? previous}
          close={() => setEditing(false)}
          apply={(points, f) => {
            props.apply(points, f);
            setEditing(false);
          }}
        />
      )}
    </>
  );
}
