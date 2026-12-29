import { displayTime, displayDay, displayZone } from "./displayTime";
import { sourceLabel } from "./marketIdentity";
import { useVisibleRows } from "./useVisibleRows";
import { memo, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { clockTime } from "../time/chartTime";
import { CircleAlert, CircleCheck, Info, Copy, Download, Search } from "lucide-react";
import { errorMessage } from "../api";
import { MobileFullPage } from "./WatchOverlays";
import { Button } from "./components/ui/button";
import { ToggleGroup, ToggleGroupItem } from "./components/ui/toggle-group";
import {
  InputGroup,
  InputGroupAddon,
  InputGroupInput,
} from "./components/ui/input-group";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "./components/ui/collapsible";
import { diagnosticVersions, logSnapshot, subscribeLogs, refreshLogs, type LogEntry } from "./logs";
import { eventLabels, trading, type TradingEvent, type TradingSession } from "./trading/trading";
import MobileSelect from "./MobileSelect";
const label = (row: LogEntry) =>
  row.result === "recovery"
    ? "恢复"
    : row.level === "error"
      ? "失败"
      : row.level === "warning"
        ? "注意"
        : row.result === "success"
          ? "成功"
          : "记录";
function LogHeading({ at, title, status, count }: { at: number; title: string; status: string; count?: number }) {
  const bad = status === "失败" || status === "注意";
  const good = status === "成功" || status === "恢复";
  const Icon = bad ? CircleAlert : good ? CircleCheck : Info;
  return <span className="log-heading">
    <Icon data-tone={bad ? "warning" : good ? "good" : "neutral"} aria-label={status} />
    <strong>{title}{count && count > 1 ? <small> ×{count}</small> : null}</strong>
    <time>{clockTime(at, displayZone())}</time>
  </span>;
}
const LogRow = memo(function LogRow({ row }: { row: LogEntry }) {
  const [copied, setCopied] = useState(false),
    [error, setError] = useState("");
  return (
    <Collapsible className="mobile-log-row">
      <CollapsibleTrigger
        render={<Button variant="plain" className="mobile-log-summary" />}
      >
        <LogHeading at={row.at} title={row.action} status={label(row)} count={row.count} />
        <span>
          {[row.object, sourceLabel(row.source), row.message].filter(Boolean).join(" · ")}
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="mobile-log-detail">
          <dl className="mobile-facts">
            <div>
              <dt>模块</dt>
              <dd>{row.module}</dd>
            </div>
            {row.count > 1 && (
              <div><dt>首次发生</dt><dd>{displayTime(row.firstAt)}</dd></div>
            )}
            <div>
              <dt>{row.count > 1 ? "最近发生" : "发生时间"}</dt>
              <dd>{displayTime(row.at)}</dd>
            </div>
            {row.source && <div><dt>行情来源</dt><dd>{sourceLabel(row.source)}</dd></div>}
            {/AKShare/i.test(row.source || "") && <div><dt>采集通道</dt><dd>AKShare</dd></div>}
            {row.code && (
              <div>
                <dt>错误码</dt>
                <dd>{row.code}</dd>
              </div>
            )}
            {row.path && (
              <div>
                <dt>接口</dt>
                <dd>{row.path}</dd>
              </div>
            )}
            {row.elapsedMs != null && (
              <div>
                <dt>耗时</dt>
                <dd>{row.elapsedMs}ms</dd>
              </div>
            )}
            {row.requestId && (
              <div>
                <dt>请求</dt>
                <dd>{row.requestId}</dd>
              </div>
            )}
            {row.relatedId && (
              <div>
                <dt>关联异常</dt>
                <dd>{row.relatedId}</dd>
              </div>
            )}
            {(row.webVersion || row.appVersion) && (
              <div>
                <dt>版本</dt>
                <dd>
                  {[row.webVersion, row.appVersion].filter(Boolean).join(" · ")}
                </dd>
              </div>
            )}
          </dl>
          <Button
            variant="ghost"
            onClick={() =>
              void navigator.clipboard
                .writeText(JSON.stringify(row, null, 2))
                .then(() => setCopied(true))
                .catch(() => setError("复制失败，请使用导出"))
            }
          >
            <Copy aria-hidden="true" />
            {copied ? "已复制" : "复制条目"}
          </Button>
          {error && <p role="alert">{error}</p>}
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
});

type LogsProps = {
  open: boolean;
  online: boolean;
  suspended: boolean;
  initialScope?: "local" | "trading";
  close(): void;
  records(): void;
  onClosed(): void;
  tradingSession: TradingSession;
};

// The portal mounts its children only when opened. Keep subscriptions, date
// formatting and row creation in that subtree, never in the More home render.
export default function LogsSheet(props: LogsProps) {
  return (
    <MobileFullPage
      open={props.open}
      suspended={props.suspended}
      close={props.close}
      title="运行日志"
      onClosed={props.onClosed}
    >
      <LogContent {...props} />
    </MobileFullPage>
  );
}

function LogContent({ open, online, initialScope = "local", records, tradingSession }: LogsProps) {
  useEffect(() => {
    if (open) refreshLogs();
  }, [open]);
  const state = useSyncExternalStore(subscribeLogs, logSnapshot, logSnapshot);
  const [scope, setScope] = useState<"local" | "trading">(initialScope),
    [filter, setFilter] = useState("all"),
    [query, setQuery] = useState(""),
    [exported, setExported] = useState(false),
    [error, setError] = useState(""),
    [accounts, setAccounts] = useState(tradingSession.accounts),
    [accountId, setAccountId] = useState(tradingSession.selected),
    [serverEvents, setServerEvents] = useState<TradingEvent[]>([]),
    [eventCursor, setEventCursor] = useState<string | null>(null),
    [eventsBusy, setEventsBusy] = useState(false);
  const eventRequest = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!online || !open || scope !== "trading") return;
    const controller = new AbortController();
    void trading.accounts(controller.signal).then(result => {
      if (controller.signal.aborted) return;
      tradingSession.accounts = result.items;
      setAccounts(result.items);
      setError("");
      const selected = result.items.some(item => item.id === accountId)
        ? accountId
        : result.items.some(item => item.id === tradingSession.selected)
          ? tradingSession.selected
          : result.items[0]?.id ?? "";
      setAccountId(selected);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [online, open, scope, tradingSession]);
  useEffect(() => {
    eventRequest.current?.abort();
    setEventsBusy(false);
    if (!open || scope !== "trading" || !accountId) return;
    const cached = tradingSession.events.get(accountId);
    setServerEvents(cached?.items ?? []);
    setEventCursor(cached?.next_cursor ?? null);
    if (!online) return;
    const controller = new AbortController();
    eventRequest.current = controller;
    setEventsBusy(true);
    setError("");
    void trading.events(accountId, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      tradingSession.events.set(accountId, result);
      setServerEvents(result.items);
      setEventCursor(result.next_cursor);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); })
      .finally(() => { if (!controller.signal.aborted) setEventsBusy(false); });
    return () => controller.abort();
  }, [online, open, scope, accountId, tradingSession]);
  const localSearch = query.trim().toLocaleLowerCase();
  const rows = scope !== "local" ? [] : !localSearch && filter === "all" ? state.rows : state.rows.filter(
    (row) =>
      (filter !== "errors" || row.level !== "info") &&
      (!localSearch || [row.action, row.message, row.module, row.object, row.source, sourceLabel(row.source), row.code]
        .join(" ")
        .toLocaleLowerCase()
        .includes(localSearch)),
  );
  const [eventQuery, setEventQuery] = useState("");
  const search = eventQuery.trim().toLocaleLowerCase();
  const matchingEvents = scope !== "trading" ? [] : !search ? serverEvents : serverEvents.filter(event =>
    [eventLabels[event.kind], event.kind, event.plan_id, event.command_id, event.id, JSON.stringify(event.payload)]
      .join(" ").toLocaleLowerCase().includes(search),
  );
  async function loadOlderEvents() {
    if (!online || !accountId || !eventCursor || eventsBusy) return;
    const controller = eventRequest.current;
    if (!controller || controller.signal.aborted) return;
    setEventsBusy(true);
    try {
      const result = await trading.events(accountId, controller.signal, eventCursor);
      if (controller.signal.aborted) return;
      const merged = [...serverEvents, ...result.items.filter(item => !serverEvents.some(old => old.id === item.id))];
      const page = { items: merged, next_cursor: result.next_cursor };
      tradingSession.events.set(accountId, page);
      setServerEvents(merged);
      setEventCursor(result.next_cursor);
    } catch (e) { if (!controller.signal.aborted) setError(errorMessage(e)); }
    finally { if (!controller.signal.aborted) setEventsBusy(false); }
  }
  const local = useVisibleRows(rows.length, filter + ":" + localSearch);
  const events = useVisibleRows(matchingEvents.length, accountId + ":" + search);
  const status = accounts.find(a=>a.id===accountId)?.trend_pending;
  return (
      <div className="mobile-logs">
        <ToggleGroup value={[scope]} onValueChange={value => value[0] && setScope(value[0] as "local" | "trading")} aria-label="日志类型">
          <ToggleGroupItem value="local">本机</ToggleGroupItem>
          <ToggleGroupItem value="trading">交易事件</ToggleGroupItem>
        </ToggleGroup>
        {scope === "local" ? <>
        <div className="mobile-log-tools">
          <ToggleGroup
            value={[filter]}
            onValueChange={(v) => v[0] && setFilter(v[0])}
            aria-label="日志范围"
          >
            <ToggleGroupItem value="all">全部</ToggleGroupItem>
            <ToggleGroupItem value="errors">异常</ToggleGroupItem>
          </ToggleGroup>
          <Button
            variant="ghost"
            aria-label="导出脱敏日志"
            onClick={() => {
              try {
                const url = URL.createObjectURL(
                  new Blob(
                    [
                      JSON.stringify(
                        {
                          exportedAt: new Date().toISOString(),
                          versions: diagnosticVersions(),
                          timezone:
                            displayZone(),
                          entries: state.rows,
                        },
                        null,
                        2,
                      ),
                    ],
                    { type: "application/json" },
                  ),
                );
                const a = document.createElement("a");
                a.href = url;
                a.download = `market-watch-logs-${new Date().toISOString().slice(0, 10)}.json`;
                a.click();
                setTimeout(() => URL.revokeObjectURL(url), 1000);
                setExported(true);
              } catch {
                setError("导出失败，请重试");
              }
            }}
          >
            <Download aria-hidden="true" />
            {exported ? "已导出" : "导出"}
          </Button>
        </div>
        <InputGroup>
          <InputGroupAddon>
            <Search aria-hidden="true" />
          </InputGroupAddon>
          <InputGroupInput
            type="search"
            aria-label="搜索日志"
            placeholder="搜索日志"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </InputGroup>
        <p className="data-caption">
          最近 7 天 · 最多 1000 条
        </p>
        {state.memoryOnly && (
          <p role="status">本机存储不可用，当前日志仅保留在内存。</p>
        )}
        {error && <p role="alert">{error}</p>}
        <div>
          {rows.slice(0, local.limit).map((row, i) => (
            <div key={row.id}>
              {(!i ||
                displayDay(row.at) !==
                  displayDay(rows[i - 1].at)) && (
                <h3 className="mobile-log-date">
                  {displayDay(row.at)}
                </h3>
              )}
              <LogRow row={row} />
            </div>
          ))}
        </div>
        {local.limit < rows.length && <Button ref={local.end} variant="ghost" onClick={local.more}>显示更多日志</Button>}
        {!rows.length && (
          <p className="data-caption">
            {state.ready
              ? query || filter !== "all"
                ? "没有符合条件的日志"
                : "暂无日志"
              : "正在读取日志…"}
          </p>
        )}
        <Button variant="ghost" onClick={records}>
          查看告警记录
        </Button>
        </> : <>
          {!online && <p className="data-caption">离线 · 仅显示已读取的交易事件</p>}
          <MobileSelect label="交易账户" value={accountId} disabled={!accounts.length} items={accounts.map(account => ({
            value: account.id,
            label: `${account.identity.broker || "历史账户"} · ${account.display_login ?? account.identity.login} · ${account.identity.environment === "archived" ? "已归档" : account.identity.environment === "live" ? "实盘" : "模拟"} ${account.identity.currency}`,
          }))} onChange={value => setAccountId(value)} />
          {status&&<details className="trading-history" key={accountId}>
            <summary>账户能力 · {status.admitted?"已开放滚动挂单":"未开放滚动挂单"}</summary>
            <p>EA {status.ea_build||"未知"} · Agent {status.agent_build||"未知"} · 网关格式 {status.gateway??"未知"}</p>
            <p>{online&&status.current?"最近完整快照":"等待当前连接核验"} · {status.captured_at?new Date(status.captured_at).toLocaleString():"时间未知"}</p>
            {!!status.blockers?.length&&<p>执行限制 · {status.blockers.join("、")}</p>}
            {Object.entries(status.missing).map(([kind,missing])=>
              <p key={kind}>{kind.replace("_"," ")} · {missing.length?"待核实 "+missing.join("、"):"票据和到期能力已上报"}</p>)}
            {Object.entries(status.symbols??{}).map(([symbol,r])=><p key={symbol}>
              {symbol} · {r.trade_allowed?"合约可交易":"合约许可待核实"} · {r.tape?"有逐笔记录":"缺少逐笔记录"} · {r.bounded_market?"已上报偏离保护":"追入受限"}
            </p>)}
          </details>}
          <InputGroup>
            <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
            <InputGroupInput type="search" aria-label="搜索交易事件" placeholder="搜索交易事件"
              value={eventQuery} onChange={e => setEventQuery(e.target.value)} />
          </InputGroup>
          {accountId && <Button variant="ghost" disabled={eventsBusy || !serverEvents.length} onClick={() => {
            const account = accounts.find(item => item.id === accountId);
            const blob = new Blob([JSON.stringify({ exported_at: new Date().toISOString(), account: account?.identity, scope: "已读取分页", events: serverEvents }, null, 2)], { type: "application/json" });
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = url;
            link.download = "trading-events.json";
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          }}><Download data-icon="inline-start" aria-hidden="true" />导出已读取事件</Button>}
          {error && <p role="alert">{error}</p>}
          {!accounts.length && <p className="data-caption">当前没有可查看的交易账户</p>}
          {accounts.length > 0 && !serverEvents.length && !eventsBusy && !error && <p className="data-caption">暂无交易事件</p>}
          {!!serverEvents.length && !matchingEvents.length && <p className="data-caption">已读取的事件中没有匹配项</p>}
          {matchingEvents.slice(0, events.limit).map((event, index) => {
            const reason = event.payload.reason || (event.payload.result as Record<string, unknown> | undefined)?.reason;
            return <article className="trading-event" key={event.id}>
              {(!index || displayDay(event.observed_at) !== displayDay(matchingEvents[index - 1].observed_at)) && <h3 className="mobile-log-date">{displayDay(event.observed_at)}</h3>}
              <Collapsible className="mobile-log-row">
                <CollapsibleTrigger render={<Button variant="plain" className="mobile-log-summary" />}>
                  <LogHeading at={event.observed_at} title={eventLabels[event.kind] || event.kind}
                    status={/unknown|blocked|rejected|failed/.test(event.kind) ? "注意" : "记录"} />
                  <span>{[event.plan_id && `计划 ${event.plan_id}`, event.command_id && `指令 ${event.command_id}`, reason].filter(Boolean).join(" · ")}</span>
                </CollapsibleTrigger>
                <CollapsibleContent><div className="mobile-log-detail">
                  <dl className="mobile-facts">
                    <div><dt>发生时间</dt><dd>{displayTime(event.occurred_at ?? event.observed_at, true)}</dd></div>
                    {event.plan_id && <div><dt>计划编号</dt><dd>{event.plan_id}</dd></div>}
                    {event.command_id && <div><dt>指令编号</dt><dd>{event.command_id}</dd></div>}
                    {reason != null && <div><dt>说明</dt><dd>{String(reason)}</dd></div>}
                    <div><dt>事件编号</dt><dd>{event.id}</dd></div>
                  </dl>
                  <pre>{JSON.stringify(event.payload, null, 2)}</pre>
                </div></CollapsibleContent>
              </Collapsible>
            </article>;
          })}
          {events.limit < matchingEvents.length && <Button ref={events.end} variant="ghost" onClick={events.more}>显示更多事件</Button>}
          {events.limit >= matchingEvents.length && eventCursor && <Button variant="outline" disabled={!online || eventsBusy} onClick={() => void loadOlderEvents()}>{eventsBusy ? "读取中…" : "更早记录"}</Button>}
        </>}
      </div>
  );
}
