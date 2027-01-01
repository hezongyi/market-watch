import { useTradingEnvironment } from "./environment";
import { useEffect } from "react";
import { planNext } from "./planNext";
import { planPresentation } from "./planPresentation";
import { planCacheKey, planKey, readDetail } from "./planRoute";
import { chartKey, latestBars } from "./planBars";
import { logTradingReadFailure, type Account, type TradingSession } from "./trading";

export function chartSource(account: Account, model: ReturnType<typeof planNext>) {
  const { step, symbol, held } = model;
  const signal = step?.condition?.signal,
    capture = step?.condition?.capture;
  const entry = step?.intent.symbol === symbol;
  const points = entry && !held && signal?.basis === "trend" ? signal.points : undefined;
  const source =
    (entry && (signal ?? capture ?? step?.stop_source)) ||
    account.exit_sources?.[symbol] ||
    account.capture_sources?.[symbol];
  const frame = (entry && (signal?.timeframe ?? capture?.timeframe ?? step?.initial_stop_v1?.timeframe)) || "H4";
  return { source, frame, points };
}

export function useWarmPlans(session: TradingSession, account: Account | undefined, enabled: boolean) {
  const {readBars,now} = useTradingEnvironment();
  const store = session.snapshots;
  useEffect(() => {
    if (!enabled || !account?.watch_v1) return;
    const plans = account.plans.filter((p) => p.approved_version && planPresentation(p).group !== "ended");
    let stopped = false;
    async function warm(row: Account["plans"][number], a: Account) {
      const key = planKey(a.id, row.id);
      let readingPlan = true;
      try {
        await store.preload(key, async () => {
          const plan = await readDetail(session, a.id, row.id);
          const existing = store.get<typeof row>(key);
          if (
            plan.version >= row.version &&
            (!existing ||
              plan.version > existing.version ||
              (plan.version === existing.version &&
                (plan.workflow?.as_of ?? 0) >= (existing.workflow?.as_of ?? 0)))
          ) {
            store.put(key, plan, "active");
          }
        });
        readingPlan = false;
        const plan = store.get<typeof row>(key);
        if (!plan || stopped || plan.version !== row.version) return;
        const model = planNext(a, plan, true, now());
        const { source, frame } = chartSource(a, model);
        if (
          !model.comparable ||
          !source?.calendar ||
          !source.revision_id ||
          source.composite_id.startsWith("mt4-btc:")
        )
          return;
        const id = chartKey(a.id, source, frame);
        await store.preload(id, async () => {
          await latestBars(store, id, source, frame, !!model.held,readBars,now());
        });
      } catch (e) {
        if (readingPlan && [401, 403, 404].includes((e as { status?: number }).status ?? 0)) {
          store.remove(key);
          session.planDetails.delete(planCacheKey(a.id, row.id));
        }
        if (!stopped && (e as Error).name !== "AbortError") logTradingReadFailure("plan preload", e);
      }
    }
    const timer = setTimeout(async () => {
      await store.ready;
      for (let i = 0; i < plans.length && !stopped && !document.hidden; i += 2) {
        await Promise.all(plans.slice(i, i + 2).map((row) => warm(row, account)));
      }
    }, 180);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [session, store, account, enabled]);
}
