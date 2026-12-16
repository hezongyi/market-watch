import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import MobileSelect from "../MobileSelect";
import { displayTime } from "../displayTime";
import { price as formatPrice } from "./format";
import { trading, accountMode, phases, type Account } from "./trading";

const symbols = ["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"];
const limits: Record<string, { spread: string; deviation: string }> = {
  EURUSD: { spread: "0.00030", deviation: "0.00020" },
  XAUUSD: { spread: "1.50", deviation: "1.00" },
  USDCAD: { spread: "0.00035", deviation: "0.00020" },
  BTCUSD: { spread: "75", deviation: "50" },
};

function estimate(account: Account, symbol: string, side: "buy" | "sell", sl: string, riskUsd: string) {
  const instrument = account.snapshot.instruments?.find(i => i.symbol === symbol);
  const quote = account.snapshot.quotes?.[symbol];
  if (!instrument || !quote || !(Number(sl) > 0) || !(Number(riskUsd) > 0)) return undefined;
  const sign = side === "buy" ? 1 : -1;
  const price = Number(side === "buy" ? quote.ask : quote.bid);
  const deviation = Number(limits[symbol]?.deviation || 0);
  const distance = sign * (price + sign * deviation - Number(sl));
  const tick = Number(instrument.tick_size || 0);
  let tickUsd = instrument.symbol === "BTCUSD" && instrument.usd_contract_size
    ? tick * Number(instrument.usd_contract_size)
    : Number(instrument.tick_value || 0);
  if (account.identity.currency === "CHF") {
    const rate = Number(account.snapshot.usd_chf_quote?.bid || 0);
    if (rate > 0) tickUsd /= rate;
  }
  const step = Number(instrument.lot_step || 0);
  if (!(distance > 0) || !(tick > 0) || !(tickUsd > 0) || !(step > 0)) return undefined;
  const unit = distance / tick * tickUsd;
  let lots = Math.floor(Number(riskUsd) / unit / step) * step;
  const minLots = Number(instrument.lot_min || 0);
  if (lots < minLots) return { error: "固定风险不足以覆盖最小手数" };
  const decimals = (instrument.lot_step.split(".")[1] || "").length;
  return { lots: lots.toFixed(decimals), risk: (lots * unit).toFixed(2) };
}

export default function DirectOpenSheet({ account, online, executable, changed, stateChanged }: {
  account: Account; online: boolean; executable: boolean; changed(): void;
  stateChanged(dirty: boolean, busy: boolean): void;
}) {
  const instruments = (account.snapshot.instruments || []).filter(i => symbols.includes(i.symbol));
  const info = account.direct_entry ?? { enabled: true, risk_usd: "10", account_risk_usd: "50",
    daily_limit: 2, used: 0, remaining: 2 };
  const [symbol, setSymbol] = useState(instruments[0]?.symbol || "EURUSD");
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [sl, setSl] = useState("");
  const [tp, setTp] = useState("");
  const [stage, setStage] = useState<"form" | "confirm">("form");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const keys = useRef({ submit: crypto.randomUUID(), body: "" });
  const quote = account.snapshot.quotes?.[symbol];
  const instrument = instruments.find(i => i.symbol === symbol);
  const estimated = estimate(account, symbol, side, sl, info.risk_usd);
  const estimatedLots = estimated && "lots" in estimated ? estimated.lots : undefined;
  const market = quote ? Number(side === "buy" ? quote.ask : quote.bid) : 0;
  const sign = side === "buy" ? 1 : -1;
  const blockedByQuota = !info.enabled || info.remaining <= 0;

  function touch() {
    stateChanged(true, false);
  }

  function edit<T>(setter: (value: T) => void, value: T) {
    setter(value);
    touch();
  }

  function validate() {
    if (!instrument) throw new Error("缺少券商合约规则");
    if (!quote) throw new Error("当前没有最新报价");
    if (!(Number(sl) > 0)) throw new Error("请填写止损价");
    const gap = sign * (market - Number(sl));
    const distance = Math.max(Number(instrument.stop_distance || 0), Number(instrument.freeze_distance || 0));
    if (gap <= 0 || (distance > 0 && gap < distance))
      throw new Error(side === "buy" ? "买入止损必须低于当前价且满足最小距离" : "卖出止损必须高于当前价且满足最小距离");
    if (tp && sign * (Number(tp) - market) <= 0)
      throw new Error(side === "buy" ? "买入止盈必须高于当前价" : "卖出止盈必须低于当前价");
  }

  async function submit() {
    if (busy || !online) return;
    setBusy(true);
    stateChanged(true, true);
    setError("");
    try {
      validate();
      const body = { symbol, order_type: side, sl, tp: tp || undefined };
      const fingerprint = JSON.stringify(body);
      if (keys.current.body !== fingerprint) {
        keys.current.body = fingerprint;
        keys.current.submit = crypto.randomUUID();
      }
      const command = await trading.directOpen(account.id, { idempotency_key: keys.current.submit, ...body });
      setResult(`${phases[command.state] || command.state} · 指令 ${command.id.slice(0, 8)} · 成交后可在订单详情转交计划管理`);
      keys.current.body = "";
      stateChanged(false, false);
      changed();
    } catch (e) {
      setError(errorMessage(e));
      stateChanged(true, false);
    } finally {
      setBusy(false);
    }
  }

  function field(id: string, label: string, value: string, setter: (value: string) => void, required = true) {
    return <Field><FieldLabel htmlFor={id}>{label}</FieldLabel><Input id={id} inputMode="decimal" autoComplete="off"
      pattern="[0-9]{1,18}(\.[0-9]{1,10})?" title="请输入十进制数，最多 10 位小数" required={required}
      value={value} disabled={busy || !!result} onChange={e => { edit(setter, e.target.value); setStage("form"); }} /></Field>;
  }

  if (result) {
    return <div className="mobile-trading">
      <div className="trading-context"><strong>市价开仓</strong><small>{account.identity.currency} {accountMode(account)}账户</small></div>
      <p role="status" className="trading-review">{result}</p>
      <p className="more-description">市价开仓是受控后备入口：固定风险 {info.risk_usd} USD、每日 {info.daily_limit} 次。成交后请在订单页点击该订单转交或加入计划管理。</p>
      <Button type="button" variant="outline" onClick={() => {
        setResult(""); setStage("form"); setError("");
      }}>返回市价开仓</Button>
    </div>;
  }

  return <div className="mobile-trading">
    <div className="trading-context"><strong>市价开仓</strong>
      <small>{account.identity.currency} {accountMode(account)}账户 · 受控后备入口</small></div>
    {stage === "form" ? <form className="trading-form" onSubmit={e => {
      e.preventDefault();
      setError("");
      try { validate(); setStage("confirm"); } catch (e) { setError(errorMessage(e)); }
    }}>
      <h3>本次开仓</h3>
      <div className="trading-review">
        <strong>固定风险 {info.risk_usd} USD</strong> · 手数按最新报价与止损自动计算<br />
        今日已用 {info.used}/{info.daily_limit} 次 · 剩余 {info.remaining} 次
      </div>
      {blockedByQuota && <p role="alert" className="mobile-inline-error">
        {info.enabled ? "今日市价开仓次数已用完，次日 00:00 UTC 重置" : "市价开仓入口已关闭"}
      </p>}
      <div className="trading-field-pair">
        <Field><FieldLabel htmlFor="direct-symbol">品种</FieldLabel><MobileSelect id="direct-symbol" disabled={busy || blockedByQuota}
          label="交易品种" value={symbol} onChange={v => { edit(setSymbol, v); setSl(""); setTp(""); }}
          items={instruments.map(i => ({ value: i.symbol, label: i.symbol }))} /></Field>
        <Field><FieldLabel htmlFor="direct-side">方向</FieldLabel><MobileSelect id="direct-side" disabled={busy || blockedByQuota}
          label="交易方向" value={side} onChange={v => { edit(setSide, v as "buy" | "sell"); setStage("form"); }}
          items={[{ value: "buy", label: "市价买入" }, { value: "sell", label: "市价卖出" }]} /></Field>
      </div>
      <div className="trading-field-pair">
        {field("direct-sl", "止损价（必填）", sl, setSl)}
        {field("direct-tp", "止盈价（选填）", tp, setTp, false)}
      </div>
      {quote && <p className="more-description">当前参考价 · Bid {formatPrice(quote.bid)} / Ask {formatPrice(quote.ask)}
        {quote.observed_at ? ` · ${displayTime(quote.observed_at, true)}` : ""}</p>}
      <p className="more-description">预计手数：{estimated && "lots" in estimated ? `${estimated.lots} 手（预计最大风险 ${estimated.risk} USD）`
        : estimated?.error || "填写止损后计算"}。实际手数以确认时最新报价为准。</p>
      <Button type="submit" disabled={busy || !online || blockedByQuota || !!estimated?.error || !estimated}>
        下一步：确认市价开仓
      </Button>
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </form> : <div className="trading-form">
      <h3>确认市价开仓</h3>
      <dl className="mobile-facts">
        <div><dt>品种 / 方向</dt><dd>{symbol} · {side === "buy" ? "市价买入" : "市价卖出"}</dd></div>
        <div><dt>最新参考价</dt><dd>{quote ? `Bid ${formatPrice(quote.bid)} / Ask ${formatPrice(quote.ask)}` : "—"}</dd></div>
        <div><dt>止损 / 止盈</dt><dd>{formatPrice(sl)} / {tp ? formatPrice(tp) : "未设置"}</dd></div>
        <div><dt>固定风险</dt><dd>{info.risk_usd} USD{estimatedLots ? ` · 预计 ${estimatedLots} 手` : ""}</dd></div>
        <div><dt>今日次数</dt><dd>剩余 {info.remaining}/{info.daily_limit} 次 · 确认后占用 1 次</dd></div>
      </dl>
      <p className="more-description">确认后立即向券商提交一次市价指令，不会创建计划，也不会自动重试。失败原因会显示在订单与记录中；成交后可从订单详情转交计划管理。</p>
      <div className="trading-form-actions">
        <Button type="button" variant="outline" disabled={busy} onClick={() => { setStage("form"); touch(); }}>上一步</Button>
        <Button type="button" disabled={busy || !online || !executable || blockedByQuota}
          onClick={() => void submit()}>{busy ? "提交中…" : `确认市价开仓（剩余 ${info.remaining} 次）`}</Button>
      </div>
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </div>}
  </div>;
}
