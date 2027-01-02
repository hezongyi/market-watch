import { createContext, useContext, useState, useEffect, useSyncExternalStore } from "react";
import { dropSnapshot, profileActive, readSnapshot, writeSnapshot, type Profile } from "../cache";

type Policy = "live" | "active" | "chart" | "history";
type Entry = { value: unknown; at: number; policy: Policy; size: number };
const name = "trading-display-v1";
const lifetime = { live: 60_000, active: 86400000, chart: 7 * 86400000, history: 30 * 86400000 };
const limit = 4_000_000;

// Display only. A cached value never attests to broker freshness or permission.
export class TradingSnapshotStore {
  private entries = new Map<string, Entry>();
  private pending = new Map<string, { promise: Promise<unknown>; controller: AbortController }>();
  private listeners = new Map<string, Set<() => void>>();
  private invalid = new Set<string>();
  private timer?: ReturnType<typeof setTimeout>;
  private bytes = 0;
  private epoch = 0;
  private restored = new Set<string>();
  private starts: number[] = [];
  private reserved = 0;
  readonly ready: Promise<void>;
  constructor(private profile?: Profile) {
    this.ready = this.restore().catch(() => {});
  }
  private async restore() {
    if (!this.profile) return;
    const saved = await readSnapshot<[string, Entry][]>(this.profile, name);
    if (!profileActive(this.profile) || this.epoch || !Array.isArray(saved?.value)) return;
    for (const [key, row] of saved.value) {
      if (!this.entries.has(key) && !this.invalid.has(key) && Date.now() - row.at < lifetime[row.policy]) {
        this.restored.add(key);
        this.insert(key, row);
      }
    }
  }
  private notify(key: string) {
    this.listeners.get(key)?.forEach((fn) => fn());
  }
  subscribe(key: string, fn: () => void) {
    const listeners = this.listeners.get(key) ?? new Set();
    this.listeners.set(key, listeners);
    listeners.add(fn);
    return () => {
      listeners.delete(fn);
      if (!listeners.size) this.listeners.delete(key);
    };
  }
  private insert(key: string, row: Entry) {
    this.bytes -= this.entries.get(key)?.size ?? 0;
    this.entries.delete(key);
    this.entries.set(key, row);
    this.bytes += row.size;
    while (this.entries.size > 96 || this.bytes > limit) {
      const [old, entry] = this.entries.entries().next().value!;
      this.entries.delete(old);
      this.invalid.delete(old);
      this.restored.delete(old);
      this.bytes -= entry.size;
      this.notify(old);
    }
    this.notify(key);
  }
  get<T>(key: string): T | undefined {
    if (this.profile && !profileActive(this.profile)) return;
    return this.entries.get(key)?.value as T | undefined;
  }
  local(key: string) {
    return !this.restored.has(key);
  }
  recent(key: string, ms: number) {
    const row = this.entries.get(key);
    return !!row && !this.invalid.has(key) && Date.now() - row.at < ms;
  }
  put<T>(key: string, value: T, policy: Policy = "history") {
    if (!key || value === undefined || (this.profile && !profileActive(this.profile))) return;
    const size = policy === "live" ? 0 : JSON.stringify(value).length * 2;
    // Large results must remain visible even if unsuitable for persistence.
    if (size > limit / 2) policy = "live";
    this.invalid.delete(key);
    this.restored.delete(key);
    this.insert(key, { value, at: Date.now(), size: policy === "live" ? 0 : size, policy });
    if (policy !== "live") this.persist();
  }
  private persist() {
    const p = this.profile;
    if (!p || this.timer) return;
    this.timer = setTimeout(() => {
      this.timer = undefined;
      const rows = [...this.entries].filter(([key, row]) => row.policy !== "live" && !this.invalid.has(key));
      void writeSnapshot(p, name, rows).catch(() => {});
    }, 250);
  }
  remove(key: string) {
    this.invalid.add(key);
    this.restored.delete(key);
    this.bytes -= this.entries.get(key)?.size ?? 0;
    this.entries.delete(key);
    this.notify(key);
    this.persist();
  }
  invalidate() {
    this.epoch++;
    this.pending.forEach((x) => x.controller.abort());
    this.pending.clear();
    for (const [key, row] of this.entries) if (row.policy !== "chart") this.invalid.add(key);
    this.persist();
  }
  clear() {
    this.invalidate();
    this.entries.clear();
    this.bytes = 0;
    this.invalid.clear();
    this.restored.clear();
    this.listeners.forEach((_, key) => this.notify(key));
    if (this.profile) void dropSnapshot(this.profile, name).catch(() => {});
  }
  // Consumers cancel their own subscription, not another view's shared GET.
  request<T>(key: string, load: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const running = this.pending.get(key);
    if (running) return running.promise as Promise<T>;
    const epoch = this.epoch;
    const controller = new AbortController();
    const promise = load(controller.signal)
      .then((value) => {
        if (epoch !== this.epoch || (this.profile && !profileActive(this.profile)))
          throw new DOMException("Expired", "AbortError");
        return value;
      })
      .finally(() => {
        if (this.pending.get(key)?.promise === promise) this.pending.delete(key);
      });
    this.pending.set(key, { promise, controller });
    return promise;
  }
  async preload(key: string, load: () => Promise<void>) {
    const now = Date.now();
    this.starts = this.starts.filter((t) => now - t < 60000);
    if (
      document.hidden ||
      !navigator.onLine ||
      this.reserved >= 2 ||
      this.starts.length >= 6 ||
      this.pending.has(key) ||
      this.recent(key, 60000)
    )
      return;
    this.starts.push(now);
    this.reserved++;
    try {
      await load();
    } finally {
      this.reserved--;
    }
  }
}

export const SnapshotContext = createContext<{ store: TradingSnapshotStore; account: string } | null>(null);
export function useTradingSnapshot<T>(key: string, provided?: TradingSnapshotStore) {
  const context = useContext(SnapshotContext);
  const store = provided ?? context?.store;
  const value = useSyncExternalStore(
    (fn) => store?.subscribe(key, fn) ?? (() => {}),
    () => store?.get<T>(key),
  );
  return { value, store };
}

// The key describes the complete resource. Refresh signals never change its identity.
export function useTradingRead<T>(
  key: string,
  enabled: boolean,
  refresh: string,
  load: (signal: AbortSignal) => Promise<T>,
  failed: (e: unknown) => void,
  success?: (value: T) => void,
) {
  const { store, value } = useTradingSnapshot<T>(key);
  const [error, setError] = useState<unknown>();
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!enabled || !key || !store) return;
    let active = true;
    setLoading(true);
    setError(undefined);
    void store
      .request(key, load)
      .then((data) => {
        if (!active) return;
        store.put(key, data);
        success?.(data);
      })
      .catch((e) => {
        if (!active || e?.name === "AbortError") return;
        if ([401, 403, 404].includes(e?.status)) store.remove(key);
        setError(e);
        failed(e);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [key, enabled, refresh, store]);
  return { value, error, loading: enabled && loading };
}
