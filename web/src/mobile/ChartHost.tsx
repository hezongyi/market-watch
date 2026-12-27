import {
  forwardRef,
  lazy,
  Suspense,
  useEffect,
  useState,
  type ComponentPropsWithoutRef,
  type RefObject,
} from "react";
import MobileChart, { type MobileChartHandle } from "./MobileChart";
import type { TradingSession } from "./trading/trading";
import { readSnapshot, writeSnapshot, type Profile } from "./cache";
import { Button } from "./components/ui/button";
import { ChartBoundary } from "./trading/TradeChartPage";
const Light = lazy(() => import("./light/LightChart"));
type Engine = "professional" | "light";
const preference = "chart-engine-v1";
export function useEngine(
  profile: Profile | undefined,
  chart: RefObject<MobileChartHandle | null>,
  symbol: string,
  target?: number,
) {
  const identity = JSON.stringify([
    profile?.origin,
    profile?.subject,
    profile?.generation,
  ]);
  const [saved, set] = useState<{ identity: string; name: Engine }>();
  const [handoff, transfer] = useState<{
    key: string;
    resolution: string;
    token: number;
  }>();
  const [temporary, temp] = useState<{
    key: string;
    reason: string;
    frame?: string;
  }>();
  const key = JSON.stringify([identity, symbol, target]);
  const fallback = temporary?.key === key ? temporary : undefined;
  useEffect(() => {
    let valid = true;
    if (profile)
      void readSnapshot<string>(profile, preference).then(
        (row) => {
          if (valid)
            set({
              identity,
              name: row?.value === "light" ? "light" : "professional",
            });
        },
        () => {
          if (valid) set({ identity, name: "professional" });
        },
      );
    return () => {
      valid = false;
    };
  }, [identity]);
  const name = saved?.identity === identity ? saved.name : undefined;
  return {
    name,
    handoff:
      handoff?.key === key
        ? { symbol, resolution: handoff.resolution, token: handoff.token }
        : undefined,
    actual: fallback ? "professional" : name,
    reason: fallback?.reason,
    frame: fallback?.frame,
    async select(next: Engine) {
      if (!profile) return;
      if (chart.current && !(await chart.current.canLeave())) return;
      await chart.current?.flush();
      const resolution = chart.current?.resolution?.();
      await writeSnapshot(profile, preference, next);
      if (resolution && next !== name)
        transfer({ key, resolution, token: Date.now() });
      temp(undefined);
      set({ identity, name: next });
    },
    fallback: (reason: string, frame?: string) => temp({ key, reason, frame }),
    restore: () => temp(undefined),
  };
}
type EngineState = ReturnType<typeof useEngine>;
export type ChartProps = Omit<
  ComponentPropsWithoutRef<typeof MobileChart>,
  "preparation"
> & {
  session: TradingSession;
  online: boolean;
  engine: EngineState;
};
export default forwardRef<
  MobileChartHandle,
  ChartProps & {
    preparation?: ComponentPropsWithoutRef<typeof MobileChart>["preparation"];
  }
>(function ChartHost({ preparation, ...p }, ref) {
  const { engine } = p;
  const [attempt, retry] = useState(0);
  const target = p.eventTarget || engine.handoff || p.target;
  useEffect(() => {
    if (!p.visible && engine.reason) engine.restore();
  }, [p.visible, engine.reason]);
  if (!engine.actual) return null;
  if (engine.actual === "professional") {
    if (!preparation) return null;
    return (
      <>
        {engine.reason && p.visible && (
          <div className="chart-event-actions">
            <Button onClick={engine.restore}>
              {engine.reason} · 返回轻量图
            </Button>
          </div>
        )}
        <MobileChart
          {...p}
          openLight={() =>
            void engine.select("light").catch((e) => p.report(String(e)))
          }
          ref={ref}
          preparation={preparation}
          target={
            engine.frame
              ? { symbol: p.symbol, resolution: engine.frame, token: -1 }
              : target
          }
        />
      </>
    );
  }
  return (
    <ChartBoundary
      key={attempt}
      fallback={
        p.visible ? (
          <div className="mobile-chart mobile-controls">
            <p>轻量图表加载失败</p>
            <Button onClick={() => retry((i) => i + 1)}>重试</Button>
            <Button onClick={() => engine.fallback("暂用专业图")}>
              用专业图打开
            </Button>
          </div>
        ) : null
      }
    >
      <Suspense
        fallback={
          p.visible ? <div className="mobile-chart" aria-busy="true" /> : null
        }
      >
        <Light {...p} target={target} ref={ref} />
      </Suspense>
    </ChartBoundary>
  );
});
