import { useTradingEnvironment } from "./environment";
import { useEffect, useState } from "react";
import type { Account } from "./trading";

export type ConnectionState = "unknown" | "connecting" | "connected" | "unstable" | "issue" | "disconnected";

export type ConnectionSample = {
  state: ConnectionState;
  lastCapture?: number;
  freshSamples: number;
  issueSamples: number;
  lastHealthy?: number;
};

const EXECUTION_FRESH_MS = 15_000;
const DISCONNECTED_AFTER_MS = 30_000;

export const connectionLabels: Record<ConnectionState, string> = {
  unknown: "等待连接",
  connecting: "连接中",
  connected: "已连接",
  unstable: "连接不稳定",
  issue: "连接异常",
  disconnected: "已断开",
};

export function advanceConnectionSample(
  previous: ConnectionSample | undefined,
  snapshot: Pick<Account["snapshot"], "captured_at" | "ea_online" | "broker_online">,
  at: number,
  observedAt?: number | null,
): ConnectionSample {
  const capturedAt = Math.min(snapshot.captured_at ?? 0, observedAt ?? Infinity);
  if (!capturedAt) return { state: "unknown", freshSamples: 0, issueSamples: 0 };

  const age = at - capturedAt;
  if (age < 0 || age >= DISCONNECTED_AFTER_MS) {
    return { state: "disconnected", lastCapture: capturedAt, freshSamples: 0, issueSamples: 0 };
  }

  if (age > EXECUTION_FRESH_MS) {
    return { state: "unstable", lastCapture: capturedAt, freshSamples: 0, issueSamples: 0 };
  }

  if (snapshot.ea_online === false || snapshot.broker_online === false) {
    const isNewIssue = capturedAt > (previous?.lastCapture ?? 0);
    const issueSamples = isNewIssue ? Math.min((previous?.issueSamples ?? 0) + 1, 2) : previous?.issueSamples ?? 1;
    return {
      state: issueSamples >= 2 ? "issue" : "unstable",
      lastCapture: capturedAt,
      freshSamples: 0,
      issueSamples,
      lastHealthy: previous?.lastHealthy,
    };
  }

  if (snapshot.ea_online !== true || snapshot.broker_online !== true) {
    return { state: "connecting", lastCapture: capturedAt, freshSamples: 0, issueSamples: 0 };
  }

  const isNewSample = capturedAt > (previous?.lastCapture ?? 0);
  const freshSamples = isNewSample ? Math.min((previous?.freshSamples ?? 0) + 1, 2) : previous?.freshSamples ?? 1;
  const recovered = previous?.state === "disconnected" || previous?.state === "unstable" || previous?.state === "issue";

  const connected = freshSamples >= 2 && (!recovered || isNewSample);
  return {
    state: connected ? "connected" : "connecting",
    lastCapture: capturedAt,
    freshSamples,
    issueSamples: 0,
    lastHealthy: connected ? capturedAt : previous?.lastHealthy,
  };
}

export type ConnectionDisplay = {
  state: "connected" | "connecting" | "waiting" | "issue" | "disconnected";
  label: string;
};

export function displayConnection(sample: ConnectionSample | undefined, online: boolean, at: number): ConnectionDisplay {
  if (!online) return { state: "waiting", label: "MT4 网络中断，状态待确认" };
  if (!sample?.lastCapture) return { state: "waiting", label: "MT4 状态待确认" };
  const age = at - sample.lastCapture;
  if (age >= DISCONNECTED_AFTER_MS || sample.state === "disconnected") {
    return { state: "disconnected", label: "MT4 已断开" };
  }
  if (age <= EXECUTION_FRESH_MS && sample.state === "connecting") return { state: "connecting", label: "MT4 连接中" };
  if (sample.state === "issue") return { state: "issue", label: "MT4 连接异常" };
  if (age <= EXECUTION_FRESH_MS && (sample.state === "connected" ||
    (sample.state === "unstable" && sample.lastHealthy != null && at <= sample.lastHealthy + EXECUTION_FRESH_MS))) {
    return { state: "connected", label: "MT4 已连接" };
  }
  return { state: "waiting", label: age > EXECUTION_FRESH_MS ? "MT4 状态已过期" : "MT4 " + connectionLabels[sample.state] };
}

// Expire the visible evidence even when the next HTTP request fails.
export function useConnectionClock(samples: Record<string, ConnectionSample | undefined>, active: boolean) {
  const { now: businessNow } = useTradingEnvironment();
  const [clock, setClock] = useState(Date.now);
  const at = Math.max(clock, businessNow());
  const next = Math.min(...Object.values(samples).flatMap(sample => sample?.lastCapture ? [
    sample.lastCapture + EXECUTION_FRESH_MS + 1,
    sample.lastCapture + DISCONNECTED_AFTER_MS,
    ...(sample.lastHealthy ? [sample.lastHealthy + EXECUTION_FRESH_MS + 1] : []),
  ] : []).filter(deadline => deadline > at));
  useEffect(() => {
    if (!active) return;
    const update = () => setClock(businessNow());
    const timer = Number.isFinite(next) ? setTimeout(update, Math.max(0, next - businessNow())) : undefined;
    document.addEventListener("visibilitychange", update);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [active, next]);
  return at;
}
