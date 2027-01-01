import { useTradingEnvironment } from "./environment";
import { PnlTiles, PnlTotals, useDistributionView } from "./PnlDistribution";
import { useEffect, useState } from "react";
import { errorMessage } from "../../api";
import MobileSheet from "../MobileSheet";
import { Button } from "../components/ui/button";
import { rangeLabel, historyQuery, type HistoryFilters } from "./ArchiveFilters";
import type { Account } from "./trading";

type Group = {
  symbol: string;
  net: string;
  closed_count: number;
  gain_count: number;
  loss_count: number;
  unknown_count: number;
  source_pl_count: number;
};
type Summary = {
  eligible: boolean;
  group: string;
  time_basis: "broker_native";
  total?: string;
  gain?: string;
  loss?: string;
  closed_count?: number;
  unknown_count?: number;
  source_pl_count?: number;
  unresolved_time_count?: number;
  items?: Group[];
};
const preference = "mw-archive-pnl-layout";

export default function ArchivePnlSheet({
  open,
  close,
  account,
  filters,
  select,
  changeGroup,
  plans,
}: {
  open: boolean;
  close(): void;
  account: Account;
  filters: HistoryFilters;
  select(symbol: string): void;
  changeGroup(): void;
  plans: boolean;
}) {
  const { api } = useTradingEnvironment();
  const [result, setResult] = useState<{ serial: string; summary: Summary }>();
  const [loading, setLoading] = useState(false),
    [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  const {area,help,actions}=useDistributionView(preference);
  const query = historyQuery(filters);
  query.set("account_id", account.archive_account_ids?.[0] ?? account.id);
  account.archive_account_ids?.forEach(id=>query.append("account_ids",id));
  const serial = query.toString();
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void api<Summary>(
      "/trading/archive/pnl?" + serial,
      undefined,
      controller.signal,
    )
      .then((summary) => {
        if (!controller.signal.aborted) setResult({ serial, summary });
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(errorMessage(reason));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, serial, retry]);
  const data = result?.serial === serial ? result.summary : undefined;
  const groups = data?.eligible ? (data.items ?? []) : [];
  const range = rangeLabel(filters);
  const kind =
    filters.group === "closed"
      ? "已平仓"
      : filters.group === "cash"
        ? "资金流水"
        : "历史挂单";
  return (
    <MobileSheet
      className="history-pnl-sheet"
      title="历史盈亏分布"
      open={open}
      close={close}
      headerActions={actions}
    >
      <div className="order-pnl archive-pnl">
        <p className="archive-pnl-scope">
          {plans ? "全部已平仓订单（含未关联）" : kind} · {range}
          {filters.symbol ? ` · ${filters.symbol}` : " · 全部品种"}
        </p>
        {help && (
          <p className="order-pnl-info">
            按历史记录的平仓日期和当前筛选范围统计，按品种汇总已实现净盈亏。费用数据齐全时计入净额；手工账本只有
            PL
            时保留原表口径。费用或盈亏不完整的记录不计入金额并单独提示。时间范围按账户保存的券商历史日期筛选。
          </p>
        )}
        {filters.group !== "closed" ? (
          <div className="archive-pnl-ineligible">
            <p>
              {filters.group === "cash"
                ? "资金流水没有交易盈亏。"
                : "历史挂单没有已实现盈亏。"}
            </p>
            <Button variant="outline" onClick={changeGroup}>
              查看已平仓盈亏
            </Button>
          </div>
        ) : (
          <>
            {loading && !data && (
              <p className="order-pnl-note" role="status">
                正在统计当前筛选范围…
              </p>
            )}
            {error && (
              <p className="order-pnl-note" role="alert">
                读取失败。
                <Button
                  variant="ghost"
                  onClick={() => setRetry((value) => value + 1)}
                >
                  重试
                </Button>
                <span className="sr-only">{error}</span>
              </p>
            )}
            {data?.eligible && (
              <>
                <PnlTotals label={data.unknown_count || data.unresolved_time_count ? "已知已实现盈亏" : "已实现净盈亏"}
                  currency={account.identity.currency} total={data.total} gain={data.gain} loss={data.loss}/>
                <PnlTiles area={area} history selected={filters.symbol} select={select} count={data.closed_count+" 笔已平仓"}
                  tiles={groups.map(g=>({symbol:g.symbol,value:g.net,unknown:!!g.unknown_count,
                    description:g.closed_count+" 笔"+(g.unknown_count?" · "+g.unknown_count+" 笔盈亏未知":"")+
                      (g.source_pl_count?" · 含原表 PL":"")}))}/>
                {!groups.length && (
                  <p className="trading-empty">
                    {loading ? "正在统计…" : "当前筛选范围内没有已平仓记录"}
                  </p>
                )}
                {!!(
                  data.unknown_count ||
                  data.unresolved_time_count ||
                  data.source_pl_count
                ) && (
                  <p className="order-pnl-note" role="status">
                    {data.unknown_count
                      ? `${data.unknown_count} 笔盈亏或费用不完整，未计入金额。 `
                      : ""}
                    {data.unresolved_time_count
                      ? `${data.unresolved_time_count} 笔缺少平仓日期，无法归入时间范围。 `
                      : ""}
                    {data.source_pl_count
                      ? `${data.source_pl_count} 笔按手工账本原表 PL 口径计入。`
                      : ""}
                  </p>
                )}
                {loading && data && (
                  <p className="order-pnl-note" role="status">
                    正在更新统计…
                  </p>
                )}
              </>
            )}
          </>
        )}
      </div>
    </MobileSheet>
  );
}
