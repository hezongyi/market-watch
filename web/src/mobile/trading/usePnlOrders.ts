import { useTradingEnvironment } from "./environment";
import { useTradingSnapshot, type TradingSnapshotStore } from "./tradingSnapshots";
import { useEffect, useState } from "react";
import { type Account } from "./trading";

// Read paginated orders from one broker snapshot; never sum across generations.
export function usePnlOrders(account: Account | undefined, active: boolean, snapshots: TradingSnapshotStore) {
  const key = "orders:" + account?.id;
  const { value: saved } = useTradingSnapshot<Account>(key, snapshots);
  const { trading } = useTradingEnvironment();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const paged = account?.page?.next_order_offset != null;
  useEffect(() => {
    if (!active || !account || !paged) return;
    const controller = new AbortController();
    setError("");
    void (async () => {
      try {
        const readKey = JSON.stringify([
          key,
          account.generation,
          account.observed_at,
          account.snapshot.captured_at,
        ]);
        const page = await snapshots.request(readKey, async (signal) => {
          const first = await trading.state(account.id, "order_offset", 0, signal);
          if (first.id !== account.id) throw new Error("订单账户不符");
          const orders = await readOrderPages(first, signal,trading);
          return { ...first, snapshot: { ...first.snapshot, orders } };
        });
        if (!controller.signal.aborted) snapshots.put(key, page, "live");
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "未能读取全部订单");
      }
    })();
    return () => controller.abort();
  }, [active, account, paged, retry, snapshots, key]);
  const source = paged ? (saved?.id === account?.id ? saved : undefined) : account;
  const outdated =
    paged &&
    (!source ||
      source.generation !== account?.generation ||
      (source.observed_at ?? 0) < (account?.observed_at ?? 0) ||
      (source.snapshot.captured_at ?? 0) < (account?.snapshot.captured_at ?? 0));
  return {
    orders: source?.snapshot.orders ?? account?.snapshot.orders ?? [],
    complete: !!source,
    snapshot: source?.snapshot,
    observedAt: source?.observed_at,
    snapshotComplete: source?.snapshot.complete,
    outdated,
    error: paged ? error : "",
    retry: () => setRetry((value) => value + 1),
  };
}

export async function readOrderPages(first: Account, signal: AbortSignal,client:typeof import("./trading").trading) {
  const orders = [...first.snapshot.orders];
  let offset = first.page?.next_order_offset;
  while (offset != null) {
    const next = await client.state(first.id, "order_offset", offset, signal);
    if (
      next.id !== first.id ||
      next.generation !== first.generation ||
      next.observed_at !== first.observed_at ||
      next.snapshot.captured_at !== first.snapshot.captured_at
    )
      throw new Error("账户正在更新，稍后重试");
    orders.push(...next.snapshot.orders);
    const following = next.page?.next_order_offset;
    if (following != null && following <= offset) throw new Error("订单分页未能继续，请重试");
    offset = following;
  }
  if (new Set(orders.map((order) => order.ticket)).size !== orders.length) throw new Error("订单分页重复，请重试");
  if (first.page && orders.length !== first.page.orders_total) throw new Error("订单尚未读取完整，请重试");
  return orders;
}
