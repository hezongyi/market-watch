import { api } from "../../api";

export type Order = { ticket: string; symbol: string; order_type: string; lots: string;
  open_price: string; sl: string; tp: string; status: string; expected_order_hash: string };
export type Intent = { action: "open" | "modify" | "cancel" | "close"; symbol: string;
  rule_version: string; order_type?: string; lots?: string; price?: string; sl?: string;
  tp?: string; ticket?: string; expected_order_hash?: string; max_spread: string;
  max_deviation: string; max_loss_usd: string };
export type Step = { id: string; after?: string; condition?: { kind: string; source?: string; threshold?: string }; intent: Intent };
export type Spec = { title: string; expires_at: number; max_account_risk_usd: string; steps: Step[] };
export type Command = { id: string; step_id: string; state: string; result?: Record<string, unknown>; payload: Intent };
export type Plan = { id: string; version: number; approved_version: number | null; state: string;
  spec: Spec; approved_spec: Spec | null; digest: string; commands: Command[] };
export type Account = { id: string; identity: { broker: string; server: string; login: string; environment: string; currency: string };
  observed_at: number | null; blockers: string[]; plans: Plan[];
  snapshot: { equity?: string; balance?: string; free_margin?: string; captured_at?: number;
    ea_online?: boolean; broker_online?: boolean; trading_allowed?: boolean; history_truncated?: boolean;
    instruments?: { symbol: string; version: string; lot_min: string; lot_step: string }[];
    quotes?: Record<string, { bid: string; ask: string; observed_at: number }>;
    orders: Order[]; history?: Order[] } };
export type TradingEvent = { id: string; kind: string; observed_at: number; occurred_at?: number; plan_id?: string; command_id?: string; payload: Record<string, unknown> };

export const phases: Record<string, string> = { accepted: "已受理", dispatched: "已发送，等待终端", executing: "终端处理中",
  succeeded: "券商已确认", rejected: "已拒绝", unknown: "结果未知，请用 MT4 核对", expired: "已过期" };
export const actions: Record<string, string> = { open: "开仓 / 挂单", modify: "修改订单", cancel: "撤销挂单", close: "平仓" };
export const orderTypes = [ { value: "buy", label: "市价买入" }, { value: "sell", label: "市价卖出" },
  { value: "buy_limit", label: "买入限价" }, { value: "sell_limit", label: "卖出限价" },
  { value: "buy_stop", label: "买入止损挂单" }, { value: "sell_stop", label: "卖出止损挂单" } ];
export const trading = {
  accounts: (signal?: AbortSignal) => api<{ items: Account[] }>("/trading/accounts", undefined, signal),
  save: (body: unknown) => api<Plan>("/trading/plans", body),
  preview: (account_id: string, plan_id: string) => api<{ issues: string[] }>("/trading/preview", { account_id, plan_id }),
  approve: (account_id: string, p: Plan, key: string) => api<Plan>("/trading/approve", { account_id, plan_id: p.id, version: p.version, digest: p.digest, idempotency_key: key }),
  submit: (account_id: string, p: Plan, step_id: string, key: string) => api<Command>("/trading/commands", { account_id, plan_id: p.id, version: p.approved_version || p.version, step_id, idempotency_key: key }),
  control: (account_id: string, p: Plan, control: string, key: string) => api<Plan>("/trading/control", { account_id, plan_id: p.id, version: p.approved_version, control, idempotency_key: key }),
  events: (account_id: string, signal?: AbortSignal) => api<{ items: TradingEvent[]; next_cursor: string | null }>(`/trading/events?account_id=${encodeURIComponent(account_id)}`, undefined, signal),
};
