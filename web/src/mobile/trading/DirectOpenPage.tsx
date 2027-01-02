import { useTradingEnvironment } from "./environment";
import {OrderParts,OrderProgress} from "./OrderParts";
import {splitLots,validParts} from "./lotAllocation";
import { acceptsPick } from "./chartData";
import {ChartTrigger} from "./OrderChart";
import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { ApiError, errorMessage } from "../../api";
import { AccountIdentity, executionEnabled } from "./AccountIdentity";
import { advanceConnectionSample, displayConnection, useConnectionClock, type ConnectionSample } from "./accountConnection";
import {
  Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle,
} from "../components/ui/card";
import { Field, FieldGroup, FieldLabel } from "../components/ui/field";
import { InputGroup, InputGroupAddon, InputGroupInput } from "../components/ui/input-group";
import { Progress } from "../components/ui/progress";
import {
  Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue,
} from "../components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "../components/ui/toggle-group";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { MobileOverlaysProvider,useOverlayBack } from "../WatchOverlays";
import {
  blockerLabels,
  logTradingReadFailure,
  type Account,
  type Command,
  type DirectOpenState,
  type Order,
} from "./trading";
import {
  defaultPreset,
  distanceUnit,
  fresh,
  presets,
  protectionPrices,
  quoteParts,
  sizeOrder,
  spreadInUnits,
  type Side,
} from "./directOpenSizing";
import "./direct-open.css";

const terminal = new Set([
  "succeeded",
  "rejected",
  "failed",
  "expired",
  "cancelled",
]);
const blockedLabels: Record<string, string> = {
  ...blockerLabels,
  COMMAND_PENDING: "有交易指令正在核对",
  DEPENDENCY_PENDING: "等待券商更新账户快照",
  PROTECTION_CHANGED: "持仓保护待核对",
};

type PendingRequest = { key: string; observedAt: number };
const QUOTE_DISPLAY_STALE_MS = 30_000;

function readPending(key: string): PendingRequest | undefined {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? "null");
    if (typeof saved?.key === "string" && Number.isSafeInteger(saved.observedAt))
      return saved;
  } catch {
    /* An unavailable store also prevents submission. */
  }
}

function readRecent(key: string): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
    return Array.isArray(saved)
      ? saved
          .filter((item): item is string => typeof item === "string")
          .slice(0, 3)
      : [];
  } catch {
    return [];
  }
}

export default function DirectOpenPage({
  account,
  initialConnection,
  profileKey,
  online,
  changed,
  close,
  viewOrder,
}: {
  account: Account;
  initialConnection?: ConnectionSample;
  profileKey: string;
  online: boolean;
  changed(): void;
  close(): void;
  viewOrder(order: Order): void;
}) {
  const { trading, now: businessNow } = useTradingEnvironment();
  const page = useRef<HTMLElement>(null);
  const submitLock = useRef(false);
  const recentKey = `mw-direct-symbols:${profileKey}:${account.id}`;
  const requestStorage = `mw-direct-request:${profileKey}:${account.id}`;
  const [pending, setPending] = useState(() => readPending(requestStorage));
  const restoredKey = useRef(pending?.key);
  const [recent, setRecent] = useState(() => readRecent(recentKey));
  const [selected, setSymbol] = useState("");
  const [side, setSide] = useState<Side>();
  const [prices, setPrices] = useState({ sl: "", tp: "" });
  const [derivedFields, setDerivedFields] = useState({sl:false, tp:false});
  const usesReference = derivedFields.sl || derivedFields.tp;
  const [preset, setPreset] = useState<typeof defaultPreset | null>(
    defaultPreset,
  );
  const [risk, setRisk] = useState<string>();
  const [picker, setPicker] = useState(false);
  const [overlayHost, setOverlayHost] = useState<HTMLDivElement | null>(null);
  const symbolPopup = useRef<HTMLDivElement>(null);
  const [snapshot, setSnapshot] = useState<DirectOpenState>();
  const [connectionSample, setConnectionSample] = useState(initialConnection);
  const connectionSamples = useMemo(() => ({ [account.id]: connectionSample }), [account.id, connectionSample]);
  const connection = displayConnection(connectionSample, online, useConnectionClock(connectionSamples, online));
  const [command, setCommand] = useState<Command>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [readFailed, setReadFailed] = useState(false);
  const [now, setNow] = useState(Date.now);

  useOverlayBack(page, leave);
  useOverlayBack(symbolPopup, () => setPicker(false));
  useEffect(() => {
    if (!online) return;
    let timer: ReturnType<typeof setTimeout>;
    let running: AbortController | undefined;
    let stopped = false;
    async function poll() {
      if (stopped || document.hidden || running) return;
      const controller = new AbortController();
      running = controller;
      try {
        const sample = await trading.directOpenState(
          account.id,
          pending,
          AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
        );
        if (stopped || controller.signal.aborted) return;
        const sampledAt = businessNow();
        setNow(sampledAt);
        setConnectionSample(previous => advanceConnectionSample(previous, sample.snapshot, sampledAt, sample.observed_at));
        setReadFailed(false);
        setSnapshot(sample);
        if (pending && sample.command) {
          const alreadyFilled = restoredKey.current === pending.key && sample.command.state === "succeeded";
          restoredKey.current = undefined;
          if (!alreadyFilled || sample.command.entry_progress || !clearPending()) setCommand(sample.command);
        }
        if (pending && sample.request_not_accepted && !submitLock.current && clearPending()) {
          setError("上笔指令未受理，请核对最新报价后提交");
        }
      } catch (reason) {
        if (!stopped && !controller.signal.aborted) {
          setNow(businessNow());
          setReadFailed(true);
          if (reason instanceof ApiError && [401, 403].includes(reason.status)) setConnectionSample(undefined);
          logTradingReadFailure("市价开仓", reason);
        }
      } finally {
        running = undefined;
        if (!stopped && !document.hidden)
          timer = setTimeout(() => void poll(), 2_000);
      }
    }
    function visibility() {
      clearTimeout(timer);
      if (document.hidden) running?.abort();
      else void poll();
    }
    document.addEventListener("visibilitychange", visibility);
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
      running?.abort();
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [account.id, online, pending, requestStorage]);

  const [parts,setParts]=useState("1");
  const touchMode=account.touch_entry_v1===true;
  const info = snapshot?.direct_entry;
  const allowedRisk = risk ?? "10";
  const instruments = snapshot?.snapshot.instruments ?? [];
  const available = instruments
    .filter((rule) => rule.trade_allowed)
    .map((rule) => rule.symbol);
  const recentAvailable = recent.filter((item) => available.includes(item));
  const symbol = selected || recentAvailable[0] || available[0] || "";
  const rule = instruments.find((item) => item.symbol === symbol);
  const quote = snapshot?.snapshot.quotes?.[symbol];
  const sampleReference = snapshot?.snapshot.references?.[symbol];
  const reference = fresh(sampleReference, now) && online && !readFailed ? sampleReference : undefined;
  const quoteFresh = fresh(quote, now) && online && !readFailed;
  const quoteOutdated = !quote || !online || now - quote.observed_at >= QUOTE_DISPLAY_STALE_MS;
  const unit = distanceUnit(symbol);
  const evaluation =
    snapshot && side
      ? sizeOrder({
          state: snapshot,
          currency: account.identity.currency,
          symbol,
          side,
          sl: prices.sl,
          tp: prices.tp,
          risk: allowedRisk,
          parts: touchMode ? parts : undefined,
          now,
        })
      : undefined;
  const calculated = evaluation?.estimate;
  const estimate = calculated;
  const currentRisk =
    info?.current_risk_usd == null ? undefined : Number(info.current_risk_usd);
  const limit = Number(info?.account_risk_usd);
  const projected =
    currentRisk !== undefined && estimate
      ? currentRisk + estimate.risk
      : undefined;
  const blocked = snapshot?.blockers[0];
  const spreadLimit = Number(snapshot?.limits[symbol]?.spread);
  const blockedReason = !online
    ? "网络中断，等待重新连接"
    : !snapshot
      ? readFailed
        ? "暂时无法读取 MT4 执行数据"
        : "正在读取 MT4 执行数据"
      : !info?.enabled
        ? "市价开仓入口已关闭"
        : info.remaining <= 0
          ? "今日市价开仓次数已用完"
          : blocked
            ? (blockedLabels[blocked] ?? "账户交易暂不可用")
            : !available.length
              ? "当前账户没有可用的交易品种"
              : !quoteFresh
                ? "等待最新 MT4 报价"
                : usesReference && !fresh(snapshot.snapshot.references?.[symbol], now)
                  ? "等待最新自建行情"
                : quote &&
                    Number(quote.ask) - Number(quote.bid) > spreadLimit + 1e-10
                  ? "当前点差超限"
                  : currentRisk === undefined || !(limit > 0)
                    ? "账户风险待核对"
                    : Number(allowedRisk) > limit ||
                        (projected !== undefined && projected > limit + 1e-8)
                      ? "下单后将超过账户风险上限"
                      : estimate?.marginBlocked
                        ? "可用保证金不足"
                        : side
                          ? (evaluation?.error ?? "")
                          : "请选择买入或卖出";
  const invalidSplit=touchMode&&(!validParts(parts)||!!(estimate&&rule&&!splitLots(estimate.lots,parts,rule).length));
  const group=command?.entry_progress;
  const done = !busy && !!command && terminal.has(command.state) && !(group?.awaiting_snapshot || Number(group?.active)>0 || Number(group?.unknown)>0 || Number(group?.pending)>0);
  const ordered = !!pending;
  const locked = busy || ordered;
  const fill =
    command?.state === "succeeded" && (!group || group.parts===1)
      ? (command.result?.order as Order | undefined)
      : undefined;
  const directionLabel = side === "buy" ? "买入" : "卖出";

  function remember(next: string) {
    const updated = [next, ...recent.filter((item) => item !== next)].slice(
      0,
      3,
    );
    setRecent(updated);
    try {
      localStorage.setItem(recentKey, JSON.stringify(updated));
    } catch {
      /* Optional preference. */
    }
  }

  function updateSymbol(next: string) {
    if (symbol === next) return;
    remember(next);
    setSymbol(next);
    setSide(undefined);
    setPrices({ sl: "", tp: "" });
    setDerivedFields({sl:false,tp:false});
    setPreset(defaultPreset);
    setError("");
  }

  function chooseSide(next: Side) {
    if (side === next) return;
    setSide(next);
    setError("");
    const automatic = !!(preset && rule?.tick_size && reference && fresh(reference, businessNow()));
    setDerivedFields({sl:automatic,tp:automatic});
    if (automatic && preset && rule && reference)
      setPrices(protectionPrices(rule, reference, next, preset));
    else if (side) setPrices({sl:"",tp:""});
  }

  function fillPreset(next: typeof defaultPreset) {
    if (!side || !rule?.tick_size || !reference || !fresh(reference, businessNow())) return;
    setDerivedFields({sl:true,tp:true});
    setPrices(protectionPrices(rule, reference, side, next));
    setPreset(next);
    setError("");
  }

  function updatePrice(field: "sl" | "tp", value: string) {
    setPrices((previous) => ({ ...previous, [field]: value }));
    setDerivedFields(previous => ({...previous, [field]:false}));
    setPreset(null);
    setError("");
  }

  function clearPending(key = pending?.key) {
    if (!key) return true;
    try {
      const saved = JSON.parse(localStorage.getItem(requestStorage) ?? "null");
      if (saved?.key === key) localStorage.removeItem(requestStorage);
      setPending(undefined);
      return true;
    } catch {
      setError("无法清除本地指令记录，请检查应用存储");
      return false;
    }
  }

  function leave() {
    if (submitLock.current) return;
    if (done) clearPending();
    close();
  }

  async function submit() {
    if (
      submitLock.current ||
      locked ||
      !side ||
      !estimate ||
      !rule ||
      !quote ||
      invalidSplit || blockedReason ||
      !fresh(quote, businessNow()) || (usesReference && !fresh(snapshot?.snapshot.references?.[symbol], businessNow()))
    )
      return;
    const saved = readPending(requestStorage);
    if (saved) {
      setPending(saved);
      return;
    }
    const key = crypto.randomUUID();
    const request = { key, observedAt: quote.observed_at };
    try {
      localStorage.setItem(requestStorage, JSON.stringify(request));
    } catch {
      setError("无法保存本地指令记录，请检查应用存储");
      return;
    }
    submitLock.current = true;
    setPending(request);
    remember(symbol);
    setBusy(true);
    setError("");
    try {
      const result = await trading.directOpen(account.id, {
        idempotency_key: key,
        ...(touchMode?{entry_policy:{mode:"manual_v1" as const,parts:Number(parts)}}:{}),
        symbol,
        order_type: side,
        sl: prices.sl,
        tp: prices.tp || undefined,
        risk_usd: allowedRisk,
        review: {
          price: side === "buy" ? quote.ask : quote.bid,
          observed_at: quote.observed_at,
          rule_version: rule.version,
          lots: estimate.lots,
        },
      });
      setCommand(result);
    } catch (reason) {
      if (
        reason instanceof ApiError &&
        [400, 401, 403, 404, 409, 422].includes(reason.status)
      ) {
        if (clearPending(key)) setError(blockedLabels[reason.code] ?? errorMessage(reason));
      }
    } finally {
      submitLock.current = false;
      setBusy(false);
    }
  }

  function reset() {
    if (!clearPending()) return;
    setCommand(undefined);
    setSide(undefined);
    setPrices({ sl: "", tp: "" });
    setDerivedFields({sl:false,tp:false});
    setPreset(defaultPreset);
    setRisk(undefined);
    setParts("1");
    setError("");
  }

  const chartContext=JSON.stringify([account.id,account.identity.environment,symbol,side,rule?.version,rule?.tick_size,prices.sl,prices.tp,account.exit_sources?.[symbol]??account.capture_sources?.[symbol]]);
  const buttonText = busy
    ? "正在提交…"
    : done
      ? command?.state === "succeeded" && fill
        ? "查看成交订单"
        : "重新开始"
      : ordered
        ? command && command.state !== "unknown"
          ? "等待券商回执"
          : "正在核对券商订单"
        : side
          ? `${directionLabel}${estimate ? " " + estimate.lots + " 手" : ""}`
          : "请选择买卖方向";
  const formatDistance = (value: number | undefined) =>
    value === undefined ? "—" : `${value.toFixed(1)} ${unit}`;
  const otherSymbols = available.filter(
    (item) => !recentAvailable.includes(item),
  );
  const riskUsage = projected ?? currentRisk;
  const failure = command?.result?.message;
  return (
    <section
      ref={page}
      className="trading-full-page direct-open-page mobile-controls"
      aria-labelledby="direct-open-title"
      data-mobile-overlay="true"
      data-mobile-dirty={busy || undefined}
    >
      <header className="trading-full-header direct-open-header">
        <Button
          type="button"
          variant="plain"
          className="direct-open-back"
          aria-label="返回订单"
          disabled={busy}
          onClick={leave}
        >
          <ArrowLeft />
        </Button>
        <div>
          <h1 id="direct-open-title">市价开仓</h1>
          <AccountIdentity account={account} connection={connection}
            permission={snapshot?.enabled ?? executionEnabled(account)} />
        </div>
        <MobileOverlaysProvider>
          <ChartTrigger key={JSON.stringify([symbol,side,rule?.version,locked])} symbol={symbol} side={side} online={online} tick={rule?.tick_size}
            referencePrice={quoteFresh?Number(side==="buy"?quote?.ask:quote?.bid):undefined}
            source={account.exit_sources?.[symbol]??account.capture_sources?.[symbol]} disabled={locked||!side}
            context={chartContext}
            actions={[{field:"sl",label:"止损",value:prices.sl},{field:"tp",label:"止盈",value:prices.tp}]}
            levels={[{label:"止损",price:+prices.sl,color:"down"},{label:"止盈",price:+prices.tp,color:"up"},
              {label:side==="buy"?"Ask":"Bid",price:quoteFresh?Number(side==="buy"?quote?.ask:quote?.bid):0,color:"muted"}]}
            apply={pick=>{
              if(pick.field==="target"||locked||submitLock.current||!online||!side||!acceptsPick(pick,chartContext,rule?.tick_size))return false;
              updatePrice(pick.field,pick.price);
              return true;
            }}/>
        </MobileOverlaysProvider>
      </header>

      <div className="trading-full-scroll direct-open-scroll">
        <div className="direct-open-symbol-row">
          <div className="direct-open-symbol-picker">
            <span id="direct-open-symbol-label">交易品种</span>
            <Select
              value={symbol || null}
              open={picker}
              onOpenChange={setPicker}
              onValueChange={(next) => { if (next !== null) updateSymbol(next); }}
              disabled={locked || !available.length}
            >
              <SelectTrigger
                className="direct-open-symbol"
                aria-labelledby="direct-open-symbol-label direct-open-symbol-value"
              >
                <SelectValue id="direct-open-symbol-value">{symbol || "—"}</SelectValue>
              </SelectTrigger>
              <SelectContent
                ref={symbolPopup}
                container={overlayHost}
                align="start"
                alignItemWithTrigger={false}
                data-mobile-overlay={picker ? "true" : undefined}
                className="watch-select-popup direct-open-symbol-list"
              >
                {[
                  { label: "最近使用", items: recentAvailable },
                  { label: "可交易品种", items: otherSymbols },
                ].filter((group) => group.items.length).map((group) => (
                  <SelectGroup key={group.label}>
                    <SelectLabel>{group.label}</SelectLabel>
                    {group.items.map((item) => {
                      const bid = snapshot?.snapshot.quotes?.[item]?.bid;
                      const itemRule = instruments.find((entry) => entry.symbol === item);
                      const parts = bid && itemRule ? quoteParts(bid, item, itemRule) : undefined;
                      return (
                        <SelectItem key={item} value={item} label={item}>
                          <span>{item}</span>
                          <b aria-hidden="true">
                            {parts ? parts.prefix + parts.emphasized + parts.fraction : "—"}
                          </b>
                        </SelectItem>
                      );
                    })}
                  </SelectGroup>
                ))}
              </SelectContent>
            </Select>
          </div>
          <span className="direct-open-quote-source">MT4 报价</span>
        </div>

        <ToggleGroup
          className="direct-open-quotes"
          variant="outline"
          value={side ? [side] : []}
          onValueChange={([next]) => {
            if (next === "buy" || next === "sell") chooseSide(next);
          }}
          disabled={locked || !rule?.trade_allowed}
          aria-label={quote && quoteOutdated ? "上次买卖报价" : "买卖报价"}
          data-stale={quoteOutdated}
        >
          {(["sell", "buy"] as const).map((direction) => {
            const value = direction === "sell" ? quote?.bid : quote?.ask;
            const label = direction === "sell" ? "卖出" : "买入";
            const parts =
              value && rule ? quoteParts(value, symbol, rule) : undefined;
            return (
              <ToggleGroupItem
                key={direction}
                value={direction}
                type="button"
                className={`direct-open-quote ${direction}`}
                aria-label={`${label} ${parts ? parts.prefix + parts.emphasized + parts.fraction : "无报价"}`}
              >
                <span>
                  {label}
                  <small>{direction === "sell" ? "BID" : "ASK"}</small>
                </span>
                <strong>
                  {parts ? (
                    <>
                      <span className="direct-quote-major">{parts.prefix}</span>
                      <span className="direct-quote-pips">
                        {parts.emphasized}
                      </span>
                      {parts.fraction && <sup>{parts.fraction}</sup>}
                    </>
                  ) : (
                    "—"
                  )}
                </strong>
              </ToggleGroupItem>
            );
          })}
          <div className="direct-open-spread">
            点差 <b>{formatDistance(quote && spreadInUnits(symbol, quote))}</b>
          </div>
        </ToggleGroup>

        <section className="direct-open-presets" aria-label="快捷止损止盈">
          <div>
            <strong>快捷止损止盈</strong>
            <small>
              {side
                ? `按点击时的 ${side === "buy" ? "Ask" : "Bid"} 计算`
                : "先选择方向"}
            </small>
          </div>
          <ToggleGroup
            className="direct-open-preset-list"
            aria-label="止损止盈快捷值"
            variant="outline"
            value={side && preset ? [`${preset.stop}-${preset.reward}`] : []}
            disabled={!side || !rule?.tick_size || !reference || locked}
          >
            {presets.map((item) => (
              <ToggleGroupItem
                key={`${item.stop}-${item.reward}`}
                type="button"
                value={`${item.stop}-${item.reward}`}
                onClick={() => fillPreset(item)}
              >
                <span>{item.stop} {unit} · {item.reward}R</span>
                {item === defaultPreset && <small>默认</small>}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </section>

        <FieldGroup className="direct-open-fields">
          <Field>
            <FieldLabel htmlFor="direct-open-stop">
              止损价 <b aria-hidden="true">必填</b>
            </FieldLabel>
            <Input
              id="direct-open-stop"
              required
              inputMode="decimal"
              autoComplete="off"
              value={prices.sl}
              disabled={locked}
              onChange={(event) => updatePrice("sl", event.target.value)}
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="direct-open-target">
              止盈价 <em aria-hidden="true">选填</em>
            </FieldLabel>
            <Input
              id="direct-open-target"
              inputMode="decimal"
              autoComplete="off"
              value={prices.tp}
              disabled={locked}
              placeholder="选填"
              onChange={(event) => updatePrice("tp", event.target.value)}
            />
          </Field>
          <Field className="direct-open-risk-field">
            <FieldLabel htmlFor="direct-open-risk">
              允许亏损 <b aria-hidden="true">必填</b>
            </FieldLabel>
            <InputGroup>
              <InputGroupInput
                id="direct-open-risk"
                aria-label="允许亏损 USD"
                required
                inputMode="decimal"
                autoComplete="off"
                value={allowedRisk}
                disabled={locked}
                onChange={(event) => {
                  setRisk(event.target.value);
                  setError("");
                }}
              />
              <InputGroupAddon align="inline-end" aria-hidden="true">USD</InputGroupAddon>
            </InputGroup>
          </Field>
        </FieldGroup>

        <Card
          size="sm"
          className="direct-open-calculation"
          role="region"
          aria-labelledby="direct-open-estimate"
          data-stale={quoteOutdated}
        >
          <CardHeader className="direct-open-calculation-heading">
            <CardTitle id="direct-open-estimate">实时估算</CardTitle>
            <CardDescription>止损风险含允许偏差</CardDescription>
          </CardHeader>
          <CardContent className="direct-open-calculation-metrics">
            <div className="direct-open-main-metrics">
              <div>
                <small>预计手数</small>
                <strong>
                  {estimate ? (
                    <>
                      {estimate.lots} <i>手</i>
                    </>
                  ) : (
                    "—"
                  )}
                </strong>
              </div>
              <div>
                <small>预计止损风险</small>
                <strong>
                  {estimate ? (
                    <>
                      {estimate.risk.toFixed(2)} <i>USD</i>
                    </>
                  ) : (
                    "—"
                  )}
                </strong>
              </div>
            </div>
            {touchMode&&<OrderParts value={parts} change={setParts} disabled={locked} total={estimate?.lots} rule={rule} manual/>}
            {!!estimate?.commission && <small>预计止损风险已含 {estimate.commission.toFixed(2)} USD 往返佣金</small>}
            {group&&<OrderProgress progress={group} offline={!online||readFailed}/>}
            <div className="direct-open-detail-metrics">
              <span>
                到止损 <b>{formatDistance(estimate?.stop)}</b>
              </span>
              {prices.tp && (
                <>
                  <span>
                    到止盈 <b>{formatDistance(estimate?.target)}</b>
                  </span>
                  <span>
                    预计盈利{" "}
                    <b>
                      {estimate?.profit === undefined
                        ? "—"
                        : `${estimate.profit.toFixed(2)} USD`}
                    </b>
                  </span>
                  <span>
                    盈利{" "}
                    <b>
                      {estimate?.rewardR === undefined
                        ? "—"
                        : `${estimate.rewardR.toFixed(1)}R`}
                    </b>
                  </span>
                </>
              )}
            </div>
          </CardContent>
          <CardFooter
            className="direct-open-account-risk"
            data-over-limit={projected !== undefined && projected > limit}
          >
            <div>
              <span>账户风险</span>
              <strong>
                {currentRisk === undefined ? (
                  "待核对"
                ) : (
                  <>
                    {currentRisk.toFixed(2)} <i>→</i>{" "}
                    {projected?.toFixed(2) ?? "—"} USD
                  </>
                )}
              </strong>
            </div>
            <small>
              下单后 · 上限 {limit > 0 ? `${limit.toFixed(2)} USD` : "—"}
            </small>
            <Progress
              className="direct-open-risk-track"
              aria-label="账户风险占用"
              max={limit > 0 ? limit : 100}
              value={limit > 0 && riskUsage !== undefined ? Math.min(riskUsage, limit) : null}
            />
          </CardFooter>
        </Card>
      </div>

      <div className="mobile-overlays" ref={setOverlayHost} />

      <footer className="direct-open-footer">
        <div className="direct-open-feedback" role="status">
          {group ? <strong>已成 {group.filled} 手 · 未派发 {group.unsent} 手{group.unknown&&+group.unknown>0?" · 结果待核对":""}</strong> : fill ? (
            <>
              <strong>券商已确认成交</strong>
              <span>
                {fill.symbol} · {fill.order_type === "buy" ? "买入" : "卖出"}{" "}
                {Number(fill.lots)} 手 · 成交价 {fill.open_price} · #
                {fill.ticket}
              </span>
            </>
          ) : done ? (
            <>
              <strong>
                {command?.state === "succeeded"
                  ? "券商已确认成交"
                  : "市价开仓未执行"}
              </strong>
              <span>
                {typeof failure === "string" ? failure : `指令 ${command?.id}`}
              </span>
            </>
          ) : ordered ? (
            <span>
              {command?.state === "unknown" || (!command && !busy)
                ? "结果待核对，请勿重复提交"
                : "收到券商回执后会在这里更新"}
            </span>
          ) : (
            <span>{error || blockedReason || "市价指令将直接提交给券商"}</span>
          )}
        </div>
        <Button
          type="button"
          className={`direct-open-submit ${side ?? ""}${command?.state === "succeeded" ? " completed" : ""}`}
          disabled={!done && (locked || invalidSplit || !!blockedReason || !estimate)}
          onClick={() => {
            if (command?.state === "succeeded" && fill) {
              if (!clearPending()) return;
              const order = {
                ...fill,
                sl: fill.sl || command.payload.sl || "0",
                tp: fill.tp || command.payload.tp || "0",
                status: fill.status || "position",
                expected_order_hash: fill.expected_order_hash || "",
              } as Order;
              viewOrder(order);
            } else if (done) {
              reset();
              changed();
            } else void submit();
          }}
        >
          {buttonText}
        </Button>
      </footer>
    </section>
  );
}
