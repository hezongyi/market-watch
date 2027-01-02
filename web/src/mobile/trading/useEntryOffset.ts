import { useTradingEnvironment } from "./environment";
import { useEffect, useState } from "react";
import { errorMessage } from "../../api";

type Result = { atr?: string; end?: number; pending?: boolean; message?: string };

export function useEntryOffset(enabled: boolean, account: string, symbol: string,
  revision: string | undefined, timeframe: string, period: number, lastBar?: number) {
  const { api } = useTradingEnvironment();
  const valid = enabled && revision && Number.isInteger(period) && period >= 2 && period <= 200;
  const key = valid ? JSON.stringify([account, symbol, revision, timeframe, period, lastBar]) : "";
  const [state, setState] = useState<Result & { key: string }>();
  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    const { signal } = controller;
    let delay = 1000;
    async function read() {
      try {
        const result = await api<Result>("/trading/entry-offset", {
          account_id: account, symbol, revision_id: revision, timeframe, period,
        }, signal);
        if (signal.aborted) return;
        setState({ key, ...result });
        if (result.pending) {
          timer = window.setTimeout(read, delay);
          delay = Math.min(30000, delay * 2);
        }
      } catch (e) {
        if (!signal.aborted) setState({ key, message: errorMessage(e) });
      }
    }
    let timer = window.setTimeout(read, 320);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [key, account, symbol, revision, timeframe, period]);
  return key && key === state?.key ? state : undefined;
}
