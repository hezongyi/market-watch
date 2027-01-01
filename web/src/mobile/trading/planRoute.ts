import { useTradingEnvironment } from "./environment";
import { useEffect, useState } from "react";
import { clearTradingReadFailure, logTradingReadFailure, type Plan, type TradingSession } from "./trading";

const pages = ["main", "timeline", "positions", "versions", "rules", "rule", "event", "edit", "join", "transfer", "review", "manage", "release"] as const;
export type PlanPage = typeof pages[number];
export type PlanRoute = { accountId: string; planId: string; page: PlanPage };

export function readPlanRoute(pathname: string): PlanRoute | undefined {
  const parts = pathname.split("/");
  if (parts.length < 5 || parts.length > 6 || parts[1] !== "trading" || parts[2] !== "plan" || !parts[3] || !parts[4]) return;
  const page = parts[5] || "main";
  if (!pages.includes(page as PlanPage)) return;
  try {
    return { accountId: decodeURIComponent(parts[3]), planId: decodeURIComponent(parts[4]), page: page as PlanPage };
  } catch { return; }
}

export function planPath(accountId: string, planId: string, page: PlanPage = "main", query?: URLSearchParams) {
  const base = `/trading/plan/${encodeURIComponent(accountId)}/${encodeURIComponent(planId)}`;
  return base + (page === "main" ? "" : "/" + page) + (query?.size ? "?" + query.toString() : "");
}

export function planCacheKey(accountId: string, planId: string) {
  return JSON.stringify([accountId, planId]);
}

export function usePlanRead(session: TradingSession, route: PlanRoute | undefined, online: boolean, refresh: number) {
  const { trading, now: businessNow, revision } = useTradingEnvironment();
  const accountId = route?.accountId;
  const planId = route?.planId;
  const key = accountId && planId ? planCacheKey(accountId, planId) : undefined;
  const [failure, setFailure] = useState<{ key: string; accessDenied: boolean }>();
  const [retry, setRetry] = useState(0);
  const [lastRead, setLastRead] = useState<{ key: string; at: number }>();
  useEffect(() => {
    if (!key || !accountId || !planId || !online) return;
    let active = true;
    let current: AbortController | undefined;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      if (!active || current || document.hidden) return;
      const controller = new AbortController();
      current = controller;
      try {
        const plan = await trading.plan(accountId!, planId!, controller.signal);
        if (controller.signal.aborted) return;
        if (plan.id !== planId || (plan.account_id && plan.account_id !== accountId))
          throw Object.assign(new Error("计划与当前账户不符"), {status: 404});
        const prior = session.planDetails.get(key!);
        if (!prior || prior.version < plan.version || (prior.version===plan.version &&
          (prior.workflow?.as_of ?? 0) <= (plan.workflow?.as_of ?? 0))) session.planDetails.set(key!, plan);
        setLastRead({ key: key!, at: businessNow() });
        setFailure(undefined);
        clearTradingReadFailure("plan detail");
      } catch (error) {
        if (controller.signal.aborted) return;
        const denied = [401, 403, 404].includes((error as { status?: number }).status ?? 0);
        if (denied) session.planDetails.delete(key!);
        setFailure({ key: key!, accessDenied: denied });
        logTradingReadFailure("plan detail", error);
      } finally {
        current = undefined;
        if (active && !document.hidden) timer = setTimeout(load, 12_000);
      }
    }
    function visibilityChanged() {
      clearTimeout(timer);
      if (document.hidden) current?.abort();
      else void load();
    }
    document.addEventListener("visibilitychange", visibilityChanged);
    void load();
    return () => {
      active = false;
      current?.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibilityChanged);
    };
  }, [revision,accountId, planId, key, online, refresh, retry, session]);
  const problem = failure?.key === key ? failure : undefined;
  return {
    plan: key && !problem?.accessDenied ? session.planDetails.get(key) : undefined,
    fresh: online && !problem && lastRead?.key === key && businessNow() - (lastRead?.at ?? 0) < 25_000,
    problem,
    retry: () => setRetry(value => value + 1),
  };
}
