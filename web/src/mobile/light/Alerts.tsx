import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, errorMessage } from "../../api";
import {
  freshDraft,
  type AlertRow,
  type Capabilities,
  type AlertConfig,
} from "../../advanced/chartAlerts";
import { readRuleSpan } from "../alertRules";
import { editablePrice } from "../alerts";
import PriceRuleSheet from "../PriceRuleSheet";
import MobileSheet from "../MobileSheet";
import { Button } from "../components/ui/button";
import { source, type Meta, type Page } from "./model";
export function ChartAlerts({
  symbol,
  frame,
  page,
  meta,
  price,
  online,
  close,
  report,
}: {
  symbol: string;
  frame: string;
  page: Page;
  meta: Meta;
  price?: string;
  online: boolean;
  close: () => void;
  report: (v: string) => void;
}) {
  const [editor, edit] = useState<{
    config: AlertConfig;
    row?: AlertRow;
    phone: boolean;
  }>();
  const [items, set] = useState<AlertRow[]>([]);
  const [error, fail] = useState("");
  const [attempt, retry] = useState(0);
  const [row, select] = useState<AlertRow>();
  const navigate = useNavigate();
  const [open, show] = useState(true);
  useEffect(() => {
    const controller = new AbortController(),
      signal = controller.signal;
    const q = source(symbol, row?.config.timeframe || frame);
    fail("");
    async function load() {
      if (!price && !row) {
        const result = await readRuleSpan(20, signal);
        if (!signal.aborted)
          set(
            result.items.filter(
              (r) =>
                editablePrice(r) &&
                r.config.series_kind === "composite" &&
                r.config.instrument === q.instrument &&
                r.config.composite_revision_id === page.revision_id,
            ),
          );
        return;
      }
      const caps = await api<Capabilities>(
        "/chart-alerts/capabilities",
        q,
        signal,
      );
      if (signal.aborted) return;
      if (
        caps.composite_revision_id !== page.revision_id ||
        !caps.sources.some((s) => s.series_kind === "composite" && s.available)
      )
        throw Error("当前版本无法创建价格告警");
      const phone = caps.phone?.available === true;
      edit({
        row,
        phone,
        config: row
          ? structuredClone(row.config)
          : freshDraft({
              instrument: q.instrument,
              series_kind: "composite",
              source: "composite",
              timeframe: frame,
              composite_revision_id: page.revision_id,
              price,
              phone_available: phone,
              display_label: meta.display_symbol || meta.symbol,
              request_id: crypto.randomUUID(),
              association: {
                workspace_id: "mobile",
                chart_id: "light",
                generation: "1",
                object_kind: null,
                object_id: null,
              },
            }),
      });
    }
    void load().catch((e) => {
      if (!signal.aborted) fail(errorMessage(e));
    });
    return () => controller.abort();
  }, [symbol, frame, price, row, attempt]);
  if (editor)
    return (
      <PriceRuleSheet
        open={open}
        initial={editor.config}
        editing={editor.row}
        label={meta.display_symbol || meta.symbol}
        name={meta.name}
        source={meta.source_display}
        frames={meta.frames}
        ntfy={editor.phone}
        online={online}
        close={() => show(false)}
        onClosed={close}
        saved={() => {
          report("价格告警已保存");
          show(false);
        }}
        report={report}
        maintain={() => {
          close();
          navigate("/data?" + new URLSearchParams({ query: meta.symbol }));
        }}
      />
    );
  return (
    <MobileSheet title="价格告警" close={close}>
      <div className="lc-list">
        {error ? (
          <Button onClick={() => retry((x) => x + 1)}>{error} · 重试</Button>
        ) : price || row ? (
          <p>正在核对告警能力…</p>
        ) : items.length ? (
          items.map((r) => (
            <button key={r.id} className="lc-row" onClick={() => select(r)}>
              {r.name}
              <small>{r.config.timeframe}</small>
            </button>
          ))
        ) : (
          <p>在图表上选价后可新建告警</p>
        )}
        <Button
          variant="outline"
          onClick={() => {
            close();
            navigate("/alerts");
          }}
        >
          全部告警
        </Button>
      </div>
    </MobileSheet>
  );
}
