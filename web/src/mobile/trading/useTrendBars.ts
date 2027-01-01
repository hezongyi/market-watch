import {useTradingEnvironment} from "./environment";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CaptureSource } from "./trading";
import type { PlanBar } from "./PlanCandleChart";
import { useEntryBars } from "./planBars";
import { refreshEntryWindow, validBars } from "./chartData";

type WindowData = { frame: string; rows: PlanBar[]; verified?: PlanBar[] };

export function useTrendBars(
  source: CaptureSource,
  frame: string,
  first: number | undefined,
  snapshot: PlanBar[] | undefined,
  enabled: boolean,
) {
  const {readBars}=useTradingEnvironment();
  const { bars, empty, failed, retry } = useEntryBars(source, frame, first, enabled);
  // Show the prior chart during a frame switch, but never operate on its rows.
  const [data, setData] = useState<WindowData | undefined>(() =>
    snapshot?.length && validBars(snapshot) ? { frame, rows: snapshot } : undefined,
  );
  const [paging, setPaging] = useState(false);
  const [fault, setFault] = useState("");
  const [earliest, setEarliest] = useState(false);
  const page = useRef<AbortController | null>(null);
  const tailValid = !!bars?.length && validBars(bars);
  const ready = !!(enabled && tailValid && data?.frame === frame && data.verified === bars);
  useEffect(() => {
    if (!bars || !tailValid) return;
    setData((old) => {
      const merged = old?.frame === frame ? refreshEntryWindow(old.rows, bars) : undefined;
      return { frame, rows: merged ?? bars, verified: bars };
    });
  }, [bars, tailValid, frame]);
  useEffect(() => {
    setEarliest(false);
    setFault("");
  }, [frame]);
  useEffect(() => {
    setPaging(false);
    return () => {
      page.current?.abort();
      page.current = null;
    };
  }, [bars, enabled, frame]);
  const older = useCallback(async () => {
    if (!ready || page.current || earliest || !data?.rows.length || fault) return;
    const abort = new AbortController();
    page.current = abort;
    const before = data.rows[0].start;
    setPaging(true);
    try {
      const part = await readBars({ ...source, timeframe: frame }, before, abort.signal);
      if (abort.signal.aborted) return;
      if (!part.length) {
        setEarliest(true);
        return;
      }
      if (!validBars(part) || part.at(-1)!.end > before) throw Error();
      setData((old) => (old === data ? { ...old, rows: part.concat(old.rows) } : old));
    } catch {
      if (!abort.signal.aborted) setFault("历史行情读取失败");
    } finally {
      if (page.current === abort) {
        page.current = null;
        setPaging(false);
      }
    }
  }, [ready, data, source, frame, earliest, fault]);
  return {
    ready,
    loadedFrame: data?.frame,
    rows: data?.rows ?? [],
    paging,
    older,
    earliest,
    problem: !enabled
      ? "离线 · 仅供查看"
      : failed
        ? "行情读取失败"
        : empty
          ? "暂无确认 K 线"
          : bars && !tailValid
            ? "行情时间或价格异常"
            : fault,
    retry: () => {
      setFault("");
      retry();
    },
  };
}
