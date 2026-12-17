import type { Account } from "./trading";

export type ConnectionState = "unknown" | "connecting" | "connected" | "unstable" | "issue" | "disconnected";

export type ConnectionSample = {
  state: ConnectionState;
  lastCapture?: number;
  freshSamples: number;
  issueSamples: number;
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
  account: Account,
  at: number,
): ConnectionSample {
  const capturedAt = account.snapshot.captured_at;
  if (!capturedAt) return { state: "unknown", freshSamples: 0, issueSamples: 0 };

  const age = at - capturedAt;
  if (age < 0 || age >= DISCONNECTED_AFTER_MS) {
    return { state: "disconnected", lastCapture: capturedAt, freshSamples: 0, issueSamples: 0 };
  }

  if (age > EXECUTION_FRESH_MS) {
    return { state: "unstable", lastCapture: capturedAt, freshSamples: 0, issueSamples: 0 };
  }

  if (account.snapshot.ea_online === false || account.snapshot.broker_online === false) {
    const isNewIssue = capturedAt > (previous?.lastCapture ?? 0);
    const issueSamples = isNewIssue ? Math.min((previous?.issueSamples ?? 0) + 1, 2) : previous?.issueSamples ?? 1;
    return {
      state: issueSamples >= 2 ? "issue" : "unstable",
      lastCapture: capturedAt,
      freshSamples: 0,
      issueSamples,
    };
  }

  if (account.snapshot.ea_online !== true || account.snapshot.broker_online !== true) {
    return { state: "connecting", lastCapture: capturedAt, freshSamples: 0, issueSamples: 0 };
  }

  const isNewSample = capturedAt > (previous?.lastCapture ?? 0);
  const freshSamples = isNewSample ? Math.min((previous?.freshSamples ?? 0) + 1, 2) : previous?.freshSamples ?? 1;
  const recovered = previous?.state === "disconnected" || previous?.state === "unstable" || previous?.state === "issue";

  return {
    state: freshSamples >= 2 && (!recovered || isNewSample) ? "connected" : "connecting",
    lastCapture: capturedAt,
    freshSamples,
    issueSamples: 0,
  };
}
