import { useEffect, useState } from "react";
import { FieldGroup, FieldDescription } from "../components/ui/field";
import { Button } from "../components/ui/button";
import { DataInput, DataSelect } from "../DataFormParts";
import MobileSheet from "../MobileSheet";
import {api, errorMessage} from "../../api";

export type HistoryFilters = {
  group: "closed" | "pending_history" | "cash";
  range: string; year: string; start: string; end: string; symbol: string;
};
export const historyDefaults = (): HistoryFilters => ({group: "closed", range: "all", year: String(new Date().getFullYear()), start: "", end: "", symbol: ""});
const types = [{value: "closed", label: "已平仓"}, {value: "pending_history", label: "历史挂单"}, {value: "cash", label: "资金流水"}];
const ranges = [{value: "all", label: "全部时间"}, {value: "30", label: "近30天"}, {value: "3m", label: "近3月"}, {value: "6m", label: "近6月"}, {value: "year", label: "指定年度"}, {value: "custom", label: "自定义日期"}];
const calendarDay = (date: Date) => date.toISOString().slice(0, 10);
const nextDay = (date: string) => calendarDay(new Date(Date.parse(date) + 86400000));

export function historyFiltered(value: HistoryFilters) {
  return value.group !== "closed" || value.range !== "all" || !!value.symbol;
}
export function historySummary(value: HistoryFilters) {
  return [types.find(type => type.value === value.group)?.label,
    value.range === "year" ? `${value.year}年` : value.range === "custom" ? `${value.start} — ${value.end}` : ranges.find(range => range.value === value.range)?.label,
    value.symbol].filter(Boolean).join(" · ");
}
/** Date fields are inclusive for the user; the archive API's end is exclusive. */
export function historyQuery(value: HistoryFilters, now = new Date()) {
  const query = new URLSearchParams({group: value.group});
  if (value.group !== "cash" && value.symbol) query.set("symbol", value.symbol);
  if (value.range === "year") {
    query.set("start", `${value.year}-01-01`); query.set("end", `${Number(value.year) + 1}-01-01`);
  } else if (value.range === "custom") {
    query.set("start", value.start); query.set("end", nextDay(value.end));
  } else if (value.range !== "all") {
    const end = calendarDay(now), start = new Date(end);
    if (value.range === "30") start.setUTCDate(start.getUTCDate() - 29);
    else {
      const day = start.getUTCDate(); start.setUTCDate(1);
      start.setUTCMonth(start.getUTCMonth() - Number(value.range.slice(0, -1)));
      const monthEnd = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)).getUTCDate();
      start.setUTCDate(Math.min(day, monthEnd));
    }
    query.set("start", calendarDay(start)); query.set("end", nextDay(end));
  }
  return query;
}

function dateError(value: HistoryFilters) {
  if (value.range === "year" && (!/^\d{4}$/.test(value.year) || Number(value.year) < 1900 || Number(value.year) > 9998)) return "请输入有效的四位年份";
  if (value.range === "custom" && (!value.start || !value.end || value.start > value.end || !Number.isFinite(Date.parse(value.start)) || !Number.isFinite(Date.parse(value.end)))) return "请选择有效的开始和结束日期";
  return "";
}

export default function ArchiveFilters({open, accountId, accountIds, value, close, apply}: {
  open: boolean; accountId?: string; accountIds?: string[]; value: HistoryFilters; close(): void; apply(value: HistoryFilters): void;
}) {
  const [draft, setDraft] = useState(value), [error, setError] = useState("");
  const [symbols, setSymbols] = useState<string[]>([]);
  const [symbolsLoading, setSymbolsLoading] = useState(true);
  const [symbolsError, setSymbolsError] = useState("");
  const [retry, setRetry] = useState(0);
  const accountIdsKey=accountIds?.join(",")??"";
  const scope = dateError(draft) ? "" : historyQuery({...draft, symbol:""}).toString();
  const needsSymbols = draft.group !== "cash";
  useEffect(() => {
    if (!open || !accountId || !scope || !needsSymbols) return;
    const controller = new AbortController();
    setSymbols([]); setSymbolsLoading(true); setSymbolsError("");
    const ids=accountIdsKey?accountIdsKey.split(","):undefined;
    const query=new URLSearchParams(scope);query.set("account_id",ids?.[0]??accountId);
    ids?.forEach(id=>query.append("account_ids",id));
    api<{items: string[]}>("/trading/archive/symbols?" + query, undefined, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return;
        setSymbols(result.items);
        setDraft(old => old.symbol && !result.items.includes(old.symbol) ? {...old, symbol:""} : old);
      })
      .catch(error => {if (!controller.signal.aborted) setSymbolsError(errorMessage(error));})
      .finally(() => {if (!controller.signal.aborted) setSymbolsLoading(false);});
    return () => controller.abort();
  }, [open, accountId, accountIdsKey, scope, needsSymbols, retry]);
  function change(patch: Partial<HistoryFilters>) {setDraft(old => ({...old, ...patch})); setError("");}
  function submit(event: React.FormEvent) {
    event.preventDefault();
    const invalid = dateError(draft);
    if (invalid) {setError(invalid); return;}
    if (needsSymbols && (symbolsLoading || symbolsError)) return;
    apply({...draft, symbol: draft.group === "cash" ? "" : draft.symbol});
  }
  return <MobileSheet title="筛选历史记录" open={open} close={close}>
    <form className="archive-filter-form" onSubmit={submit}>
      <FieldGroup>
        <DataSelect label="记录类型" items={types} value={draft.group} onChange={group => change({group: group as HistoryFilters["group"]})} />
        {draft.group === "pending_history" && <FieldDescription>已撤销或已结束的挂单；当前有效挂单在「订单」中查看。</FieldDescription>}
        <DataSelect label="时间范围" items={ranges} value={draft.range} onChange={range => change({range})} />
        {draft.range === "year" && <DataInput label="年度" type="number" min="1900" max="9998" required inputMode="numeric" value={draft.year} onChange={event => change({year: event.target.value})} />}
        {draft.range === "custom" && <div className="archive-date-fields">
          <DataInput label="开始日期" type="date" required value={draft.start} max={draft.end || "9998-12-31"} onChange={event => change({start: event.target.value})} />
          <DataInput label="结束日期" type="date" required value={draft.end} min={draft.start} max="9998-12-31" onChange={event => change({end: event.target.value})} />
        </div>}
        {draft.group !== "cash" && <>
          <DataSelect label="交易品种" value={draft.symbol} disabled={!scope || symbolsLoading || !!symbolsError}
            items={[{value:"", label:"全部品种"}, ...symbols.map(symbol => ({value:symbol, label:symbol}))]}
            onChange={symbol => change({symbol})} />
          {scope && symbolsLoading && <FieldDescription>正在读取历史品种…</FieldDescription>}
          {scope && !symbolsLoading && !symbolsError && !symbols.length && <FieldDescription>当前类型和时间范围内暂无交易品种。</FieldDescription>}
          {symbolsError && <FieldDescription role="alert">品种读取失败。<Button type="button" variant="ghost" onClick={() => setRetry(value => value + 1)}>重试</Button></FieldDescription>}
        </>}
      </FieldGroup>
      {error && <p className="mobile-inline-error" role="alert">{error}</p>}
      <div className="archive-filter-actions">
        <Button type="button" variant="outline" onClick={() => {setDraft(historyDefaults()); setError("");}}>重置</Button>
        <Button type="submit" disabled={!!scope && needsSymbols && (symbolsLoading || !!symbolsError)}>应用</Button>
      </div>
    </form>
  </MobileSheet>;
}
