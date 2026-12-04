import type { AlertRow } from "../advanced/chartAlerts";
import { alertDistance } from "./alertDistance";
import { RulePrice } from "./RulePrice";
import { displayTime } from "./displayTime";
import {
  quoteClock,
  quoteFresh,
  quoteMatches,
  type RuleQuote,
} from "./useAlertQuotes";

export default function AlertRuleQuote({
  row,
  quote,
  connected,
  now,
}: {
  row: AlertRow;
  quote?: RuleQuote;
  connected: boolean;
  now: number;
}) {
  const value = quote?.snapshot?.price ?? quote?.v?.lp,
    at = quoteClock(quote);
  const matched = !!quote && quoteMatches(row, quote),
    fresh = matched && quoteFresh(quote, connected, now);
  const closed = quote?.v?.market_session === "closed";
  const precision =
    typeof quote?.v?.display_precision === "number"
      ? quote.v.display_precision
      : row.market_identity?.precision;
  return (
    <span className="alert-rule-quote" data-fresh={fresh || undefined}>
      <span className="alert-quote-label">
        {closed ? "休市 · 最后价" : fresh ? "最新价" : "末次报价"}
      </span>
      <RulePrice
        value={matched ? value : undefined}
        precision={precision}
        fit
      />
      <small>
        {fresh && typeof precision === "number"
          ? alertDistance(row.config, value, precision)
          : quote && !matched
            ? "来源待核实"
            : at
              ? displayTime(at, true)
              : "等待报价"}
      </small>
    </span>
  );
}
