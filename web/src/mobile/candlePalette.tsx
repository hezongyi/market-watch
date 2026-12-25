import { createContext, useContext, useMemo, useState, type ReactNode } from "react";

export const styles = ["TradingView 经典", "Binance 经典", "专业蓝白", "经典黑白", "MT4 经典"];
export const backgrounds = ["自动", "纯黑", "炭灰", "深蓝", "雾灰", "纯白"];
export const papers = ["", "#000000", "#101317", "#131722", "#eff2f6", "#ffffff"];
type Settings = { id: number; bg: number; reverse: boolean };
const initial: Settings = { id: 0, bg: 0, reverse: false };
const key = "mw.mobile.candles.v1";

function read(): Settings {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "null");
    if (
      value &&
      Number.isInteger(value.id) &&
      styles[value.id] &&
      Number.isInteger(value.bg) &&
      backgrounds[value.bg] &&
      typeof value.reverse === "boolean"
    )
      return { id: value.id, bg: value.bg, reverse: value.reverse };
  } catch {
    /* Private browsing can disable storage. */
  }
  return initial;
}

export function palette({ id, bg, reverse }: Settings, light: boolean) {
  const paper = papers[bg] || (id === 4 ? papers[1] : light ? papers[4] : papers[2]);
  const pale = paper === papers[4] || paper === papers[5];
  const [positive, negative] = (
    pale
      ? [
          ["#008879", "#e04848"],
          ["#009c68", "#ef3d58"],
          ["#2563eb", "#687990"],
          ["#212831", "#212831"],
          ["#008400", "#008400"],
        ]
      : [
          ["#26a69a", "#ef5350"],
          ["#0ecb81", "#f6465d"],
          ["#4285f4", "#d1d4dc"],
          ["#edf1f8", "#edf1f8"],
          ["#00ff00", "#00ff00"],
        ]
  )[id];
  const up = { stroke: positive, fill: id >= 3 ? paper : positive };
  const down = { stroke: negative, fill: id === 4 ? (pale ? "#101317" : "#ffffff") : negative };
  return {
    paper,
    up: reverse ? down : up,
    down: reverse ? up : down,
    outlined: id >= 3,
    axis: pale ? "#53637a" : "#a8b4c5",
    grid: pale ? "#d7dee6" : "#2c333e",
    text: pale ? "#14202f" : "#edf1f8",
  };
}
export type Palette = ReturnType<typeof palette>;
export function overrides(p: Palette) {
  return {
    "paneProperties.backgroundType": "solid",
    "paneProperties.background": p.paper,
    "paneProperties.vertGridProperties.color": p.grid,
    "paneProperties.horzGridProperties.color": p.grid,
    "scalesProperties.textColor": p.axis,
    "scalesProperties.lineColor": p.grid,
    "paneProperties.crossHairProperties.color": p.axis,
    "mainSeriesProperties.candleStyle.upColor": p.up.fill,
    "mainSeriesProperties.candleStyle.downColor": p.down.fill,
    "mainSeriesProperties.candleStyle.drawBorder": true,
    "mainSeriesProperties.candleStyle.borderUpColor": p.up.stroke,
    "mainSeriesProperties.candleStyle.borderDownColor": p.down.stroke,
    "mainSeriesProperties.candleStyle.wickUpColor": p.up.stroke,
    "mainSeriesProperties.candleStyle.wickDownColor": p.down.stroke,
  };
}
const PaletteContext = createContext({
  settings: initial,
  light: false,
  colors: palette(initial, false),
  change: (_patch: Partial<Settings>) => {},
});
export const usePalette = () => useContext(PaletteContext);
export function CandleProvider({
  children,
  light,
  report,
}: {
  children: ReactNode;
  light: boolean;
  report: (msg: string) => void;
}) {
  const [settings, set] = useState(read);
  const colors = useMemo(() => palette(settings, light), [settings, light]);
  const value = useMemo(
    () => ({
      settings,
      light,
      colors,
      change(patch: Partial<Settings>) {
        const next = { ...settings, ...patch };
        set(next);
        try {
          localStorage.setItem(key, JSON.stringify(next));
        } catch {
          report("配色仅本次有效，本机存储不可用");
        }
      },
    }),
    [settings, light, report, colors],
  );
  return <PaletteContext.Provider value={value}>{children}</PaletteContext.Provider>;
}
