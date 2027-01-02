import { api } from "../../api";
import {
  createTrading,
  TradingSession,
  type Account,
} from "../trading/trading";
import { readBarsWith } from "../trading/barsReader";
import type { PlanBar } from "../trading/PlanCandleChart";

export type Practice = {
  model?: string;
  allow_gaps?: boolean;
  gaps?: Partial<
    Record<"prefix" | "play", { first: number; last: number; minutes: number }>
  >;
  blocked?: { at: number; reason: string };
  source: string;
  symbol: string;
  frame: string;
  balance: number;
  end: number;
  at: number;
  last_bar: number;
  tab?: string;
  lines?: Record<string, import("../trading/trading").ExitLinePoint[]>;
  parent?: string;
};
export type View = {
  playback?: Practice;
  archive?: unknown;
  session_id: string;
  account_id: string;
  version: number;
  at: number;
  status: string;
  state: Account;
  history: unknown;
  events: unknown;
  bars: Record<string, PlanBar[]>;
};
type Reply = {
  version: number;
  session_id: string;
  result?: unknown;
  actions?: unknown[];
  trace?: unknown[];
};
const endpoint = "/trading/simulations";
export async function createSession(sample: string) {
  const item = await api<Reply>(endpoint, {
    action: "create",
    params: { sample },
    version: 0,
    idempotency_key: crypto.randomUUID(),
  });
  return item.session_id;
}

export class SimulationClient {
  view?: View;
  pending = false;
  closed = false;
  constructor(
    readonly id: string,
    readonly changed: (v: View) => void,
    readonly url: typeof endpoint | "/trading/practice" = endpoint,
  ) {}
  authenticate() {
    return api<{ csrf: string }>("/session");
  }
  catalog<T>() {
    if (this.url !== "/trading/practice") throw Error("仅限历史复盘");
    return api<T>(this.url);
  }
  beginPractice(params: Record<string, unknown>) {
    if (this.url !== "/trading/practice" || this.id)
      throw Error("仅限复盘首页");
    return api<Reply>(this.url, {
      action: "create",
      params,
      version: 0,
      idempotency_key: crypto.randomUUID(),
    });
  }
  get account() {
    return "sim-" + this.id;
  }
  async refresh() {
    const v = await api<View>(this.url, {
      session_id: this.id,
      account_id: this.account,
      action: "inspect",
      version: 0,
      idempotency_key: crypto.randomUUID(),
    });
    if (
      v.session_id !== this.id ||
      v.state.id !== this.account ||
      v.account_id !== this.account
    )
      throw Error("会话标识不匹配");
    if (!this.closed && (!this.view || v.version > this.view.version)) {
      if (v.playback) {
        this.session.accounts = [structuredClone(v.state)];
        this.session.selected = v.account_id;
        this.session.readAt = v.at;
      }
      this.view = v;
      this.changed(v);
    }
  }
  private reads = new Map<string, Promise<Reply>>();
  action(action: string, params: Record<string, unknown> = {}) {
    if (!["preview", "review", "trend", "entry_stop"].includes(action))
      return this.send(action, params);
    const key = JSON.stringify([this.view?.version, action, params]);
    const prior = this.reads.get(key);
    if (prior) return prior;
    const promise = this.send(action, params).finally(() =>
      this.reads.delete(key),
    );
    this.reads.set(key, promise);
    return promise;
  }
  private async send(action: string, params: Record<string, unknown> = {}) {
    const readOnly = ["preview", "review", "trend", "entry_stop"].includes(
      action,
    );
    if (this.closed || !this.view || this.pending)
      throw Error("请等待模拟会话同步");
    if (!readOnly) this.pending = true;
    try {
      const req = {
        session_id: this.id,
        account_id: this.account,
        action,
        params,
        version: this.view.version,
        idempotency_key:
          typeof params.idempotency_key === "string"
            ? action + "-" + params.idempotency_key
            : crypto.randomUUID(),
      };
      const reply = await api<Reply>(this.url, req);
      if (readOnly) {
        if (this.closed || this.view?.version !== reply.version)
          throw Error("会话已变化，请重新审阅");
      } else await this.refresh();
      return reply;
    } finally {
      if (!readOnly) this.pending = false;
    }
  }
  transport: typeof api = async <T>(
    path: string,
    body?: unknown,
    signal?: AbortSignal,
  ): Promise<T> => {
    signal?.throwIfAborted();
    if (this.closed || !this.view) throw Error("模拟会话已断开");
    const [url, search] = path.split("?"),
      query = new URLSearchParams(search);
    const { account_id, ...params } = (body ?? {}) as Record<string, unknown>;
    const id = account_id ?? query.get("account_id");
    if (id != null && id !== this.account) throw Error("无法跨账户操作");
    const state = this.view.state;
    if (!body) {
      if (this.view.playback && this.view.archive) {
        if (url === "/trading/archive/orders")
          return structuredClone(this.view.archive) as T;
        if (url === "/trading/archive/pnl") return { eligible: false } as T;
        if (url === "/trading/archive/symbols") return { items: [] } as T;
      }
      if (url === "/trading/history/plans")
        return structuredClone(this.view.history) as T;
      if (url === "/trading/events")
        return structuredClone(this.view.events) as T;
      if (url === "/trading/accounts/summary" || url === "/trading/accounts")
        return structuredClone({ items: [state] }) as T;
      if (url === "/trading/state" || url === "/trading/overview")
        return structuredClone(state) as T;
      if (url.startsWith("/trading/plans/")) {
        const plan = state.plans.find((p) => p.id === url.split("/").at(-1));
        if (!plan) throw Error("模拟计划不可用");
        return structuredClone(plan) as T;
      }
      if (
        url === "/market-data/composites/chart/chart" &&
        query.get("revision_id") === "rev"
      ) {
        const frame = query.get("timeframe")!,
          bars = this.view.bars[frame];
        if (!bars) throw Error("当前样例不支持该周期");
        return {
          bars: bars
            .filter((b) => b.end <= Number(query.get("before")))
            .slice(-Number(query.get("count"))),
        } as T;
      }
      if (url === "/market-data/composites/chart")
        return {
          id: "chart",
          active_revision_id: "rev",
          frames: Object.keys(this.view.bars),
        } as T;
      if (url === "/trading/templates")
        return { items: [], next_cursor: null } as T;
    } else if (account_id === this.account) {
      if (
        url === "/trading/requests/lookup" &&
        typeof params.idempotency_key === "string"
      ) {
        const result = await api<{ found: boolean }>(
          this.url,
          {
            action: "lookup",
            session_id: this.id,
            account_id: this.account,
            version: this.view.version,
            idempotency_key: "activate-" + params.idempotency_key,
            params,
          },
          signal,
        );
        if (result.found) await this.refresh();
        return result as T;
      }
      const operations: Record<string, string> = {
        "/trading/plans": "save",
        "/trading/preview-entry": "preview",
        "/trading/preview": "review",
        "/trading/trend-preview": "trend",
        "/trading/entry-stop": "entry_stop",
        "/trading/approve": "approve",
        "/trading/commands": "manual",
        "/trading/control": "control",
        ["/trading/plans/" + params.plan_id + "/approve-and-start"]: "activate",
        ["/trading/plans/" + params.plan_id + "/apply"]: "apply",
      };
      const action = operations[url];
      if (action) return (await this.action(action, params)).result as T;
    }
    throw Error("此操作在虚拟会话中不可用");
  };
  trading = createTrading(this.transport, this.transport);
  session = new TradingSession(undefined, this.transport, this.trading);
  now = () => this.view?.at ?? 0;
  environment = {
    api: this.transport,
    trading: this.trading,
    now: this.now,
    virtual: true,
    revision: 0,
    startLabel: "模拟启动",
    readBars: readBarsWith.bind(null, this.transport),
  };
}
