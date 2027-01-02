import {api as defaultApi} from "../../api";
import { acceptsPick, tickPrice, validBars } from "./chartData";
import { readBarsWith } from "./planBars";
import type { PlanBar } from "./PlanCandleChart";
import type { Account, CaptureSource, ExitLinePoint } from "./trading";

export type ChartIntent = {
  token: string;
  accountId: string;
  source: CaptureSource;
  basis: string;
  frame: string;
  symbol: string;
  side: "buy" | "sell";
  points: ExitLinePoint[];
  bars: PlanBar[];
  contract: string;
  tick: string;
};
export type ChartPreset = Pick<ChartIntent, "symbol" | "side" | "frame"> & {
  target?: string;
  points?: ExitLinePoint[];
};
export function contractFor(
  account: Account,
  source: CaptureSource,
  symbol: string,
  basis: string,
) {
  const current =
    account.exit_sources?.[symbol] ?? account.capture_sources?.[symbol];
  const instrument = account.snapshot.instruments?.find(
    (i) => i.symbol === symbol,
  );
  if (
    account.identity.environment === "archived" ||
    !current ||
    !source.composite_id ||
    source.composite_id.startsWith("mt4-btc:") ||
    current.composite_id !== source.composite_id ||
    !source.revision_id ||
    current.revision_id !== source.revision_id ||
    !source.calendar ||
    current.calendar !== source.calendar ||
    basis !== "bid" ||
    !instrument?.tick_size ||
    !instrument.version
  )
    throw Error("账户合约与当前行情源、版本或报价口径不一致");
  return instrument;
}
export async function verifyChartIntent(
  account: Account,
  d: ChartIntent,
  signal: AbortSignal,
  readBars = readBarsWith.bind(null, defaultApi),
): Promise<ChartPreset> {
  const instrument = contractFor(account, d.source, d.symbol, d.basis);
  if (
    account.id !== d.accountId ||
    instrument.version !== d.contract ||
    instrument.tick_size !== d.tick ||
    (account.watch_v1
      ? !instrument.trade_allowed || !account.trend_pending?.symbols?.[d.symbol]?.gtc?.rolling ||
        !account.exit_sources?.[d.symbol] || d.points.length !== 2 || d.frame === "M1"
      : !["EURUSD", "USDCAD", "XAUUSD", "BTCUSD"].includes(d.symbol))
  )
    throw Error("合约已变化，请返回图表重新选择");
  if (
    !["H1", "H4", "D1"].includes(d.frame) &&
    !(account.identity.environment === "demo" && d.frame === "M1")
  )
    throw Error("请在支持入场的周期选价");
  if (
    ![1, 2].includes(d.points.length) ||
    d.bars.length !== d.points.length ||
    !validBars(d.bars)
  )
    throw Error("请重新选择锚点");
  const points = await Promise.all(
    d.points.map(async (pt, i) => {
      const bar = d.bars[i],
        price = tickPrice(pt.price, d.tick);
      if (!price || +price !== +pt.price || bar.start !== pt.start)
        throw Error("价格不符合账户最小变动单位");
      const rows = await readBars(
        { ...d.source, timeframe: d.frame },
        bar.end,
        signal,
      );
      if (
        !rows.some((b) => b.start === pt.start) ||
        !acceptsPick(
          {
            bar,
            context: d.token,
            price,
            field: "target",
            mode: pt.field === "price" ? "cursor" : pt.field,
          },
          d.token,
          d.tick,
          rows,
        )
      )
        throw Error("K 线尚未确认或已修订，请重新选择");
      return { ...pt, price };
    }),
  );
  return {
    symbol: d.symbol,
    frame: d.frame,
    side: d.side,
    ...(points.length === 1 ? { target: points[0].price } : { points }),
  };
}
