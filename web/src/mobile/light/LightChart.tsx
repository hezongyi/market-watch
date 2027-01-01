import { studyReadout, volumeLabel } from "./readouts";
import { useChartTrading } from "./Trading";
import { ChartAlerts } from "./Alerts";
import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ArrowLeft,
  ChartNoAxesCombined,
  ChevronDown,
  Crosshair,
  Ellipsis,
  RefreshCw,
  ChevronsRight,
  TrendingUp,
  Minus,
  Trash2,
  Pencil,
  ChartCandlestick,
  X,
} from "lucide-react";
import { chartPricePrecision } from "mw-chart:price-format";
import type { ChartProps } from "../ChartHost";
import type { MobileChartHandle } from "../MobileChart";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Button } from "../components/ui/button";
import { MobileOverlaysProvider, MobileConfirm } from "../WatchOverlays";
import { ChartCredit } from "../trading/TradeChartPage";
import { displayLocalTime, displayOffset } from "../displayTime";
import MobileSheet from "../MobileSheet";
import { EventLocationSummary } from "../EventLocationSummary";
import { useSaved } from "./snapshots";
import { useFeed } from "./feed";
import {
  knownProfiles,
  projectStudy,
  studyKey,
  useCatalog,
  useStudies,
} from "./indicators";
import {
  defaults,
  frameOf,
  resolutions,
  validDrawing,
  type Layout,
  type Drawing,
} from "./model";
import Surface, {
  type Actions,
  type Level,
  type Picked,
  type View,
} from "./Surface";
import { Periods, Search, Studies } from "./Tools";
import { Anchors, type Editing } from "./editor";
import "./light.css";

const tools = {
  period: "选择周期",
  studies: "指标",
  lines: "画线",
  more: "图表工具",
};
const validLayout = (v: Layout) =>
  !!v &&
  !!resolutions[v.frame] &&
  Array.isArray(v.favorites) &&
  v.favorites.every((f) => !!resolutions[f]) &&
  Array.isArray(v.studies) &&
  v.studies.every((s) => s?.id && s.name && s.params && s.inputs);
const validLines = (v: Drawing[]) =>
  Array.isArray(v) &&
  v.every(
    (d) =>
      d?.id &&
      Array.isArray(d.original) &&
      Array.isArray(d.points) &&
      [1, 2].includes(d.points.length) &&
      d.points.every(
        (p) => p && Number.isFinite(+p.price) && Number.isSafeInteger(p.start),
      ),
  );
const empty: Drawing[] = [];
export default forwardRef<MobileChartHandle, ChartProps>(
  function LightChart(p, ref) {
    const layout = useSaved(
      p.profile,
      "light-chart-layout-v1",
      defaults,
      validLayout,
    );
    if (layout.error)
      return (
        <div hidden={!p.visible} className="mobile-chart lc-loading">
          本机布局读取失败
          <Button
            onClick={() =>
              void layout.save(defaults).catch((e) => p.report(String(e)))
            }
          >
            重置轻量布局
          </Button>
          <Button onClick={() => p.engine.fallback("布局不可用")}>
            用专业图打开
          </Button>
        </div>
      );
    if (!layout.value) return null;
    return (
      <Workspace
        {...p}
        ref={ref}
        layout={layout.value}
        flush={layout.flush}
        persist={layout.save}
      />
    );
  },
);
const Workspace = forwardRef<
  MobileChartHandle,
  ChartProps & {
    layout: Layout;
    persist: (v: Layout) => Promise<void>;
    flush: () => Promise<void>;
  }
>(function Workspace(p, ref) {
  const {
    symbol,
    visible,
    profile,
    online,
    target,
    eventTarget: event,
    layout,
  } = p;
  const [override, setFrame] = useState<{
    token?: number;
    symbol: string;
    frame: string;
  }>();
  const frame =
    override?.symbol === symbol && override.token === target?.token
      ? override.frame
      : frameOf(target?.symbol === symbol ? target.resolution : undefined) ||
        layout.frame;
  const active = visible && online;
  const feed = useFeed(
    profile,
    p.connection,
    symbol,
    frame,
    active,
    event,
    p.report,
  );
  const { key, page, meta } = feed;
  const [alert, alerting] = useState<{ price?: string }>();
  const [panel, open] = useState<keyof typeof tools | "search">();
  const [cursor, choose] = useState<Picked>();
  const [focus, enlarge] = useState<string>();
  const [edit, editing] = useState<Editing>();
  const [remove, deleting] = useState<Drawing>();
  const [notice, tell] = useState("");
  const [away, setAway] = useState(false);
  const [hidden, hide] = useState(false);
  const [locate, again] = useState(0);
  const [position, status] = useState({ status: "waiting", reason: "" });
  const loc = useRef("");
  const commands = useRef<Actions | undefined>(undefined);
  const views = useRef(new Map<string, View>());
  const lineKey =
    "light-chart-drawings-v1/" + encodeURIComponent(symbol) + "/" + frame;
  const drawings = useSaved(profile, lineKey, empty, validLines);
  const catalog = useCatalog(active);
  const supported = layout.studies.filter(
    (s) =>
      catalog.value[s.name] &&
      (!s.version || s.version === catalog.value[s.name].version) &&
      (!catalog.value[s.name].render_profile ||
        knownProfiles.includes(catalog.value[s.name].render_profile!)),
  );
  const reads = useStudies(
    symbol,
    frame,
    feed.stale ? undefined : page,
    supported,
    p.connection.client,
    feed.settled,
    feed.retry,
  );
  const plots = useMemo(
    () =>
      layout.studies.flatMap((s) => {
        const result =
          !s.hidden && projectStudy(s, catalog.value, reads.table[studyKey(s)]);
        return result ? [result] : [];
      }),
    [layout.studies, catalog.value, reads.table],
  );
  const frames = Array.isArray(meta?.frames)
    ? meta.frames.filter((f) => resolutions[f])
    : Object.keys(resolutions);
  const last = page?.bars.at(-1),
    bar = cursor ? page?.bars.find((b) => b.start === cursor.bar.start) : last;
  const precision = chartPricePrecision({
    mw_range_source: meta?.source,
    mw_display_precision: meta?.precision,
    type: "forex",
  });
  const digits = Math.max(
    0,
    Math.min(
      10,
      meta?.precision ??
        page?.precision ??
        precision?.(Number(last?.close)) ??
        5,
    ),
  );
  const code =
    meta?.display_symbol ||
    meta?.symbol ||
    page?.symbol ||
    symbol.split(":").at(-1)?.slice(0, 10);
  const lines = useMemo(
    () =>
      page
        ? (drawings.value || []).filter(
            (d) => validDrawing(d, page) && edit?.draft.id !== d.id,
          )
        : [],
    [drawings.value, page, edit],
  );
  const trade = useChartTrading(
    p.session,
    symbol,
    page,
    frame,
    !event && active && !feed.stale,
    digits,
    p.rememberSymbol,
  );
  const anchor =
    event?.bar && resolutions[frame] !== event.resolution
      ? event.bar.end - 1
      : event?.anchorMs;
  const levels = useMemo<Level[]>(() => {
    const ls: Level[] = [];
    if (edit?.draft.points.length === 1)
      ls.push({
        at: edit.draft.points[0].start,
        label: "A",
        price: +edit.draft.points[0].price,
        color: "#2784f7",
      });
    if (
      event &&
      event.anchorKind !== "approximate-time" &&
      !hidden &&
      position.status === "located"
    ) {
      ls.push({
        at: anchor,
        price: +event.price,
        label: event.trade ? "入场" : "触发",
        color: "#2584ff",
      });
      if (!event.trade && event.leftKind === "price" && +event.threshold > 0)
        ls.push({
          price: +event.threshold,
          label: "阈值",
          color: "#e89b37",
          dashed: true,
        });
      if (event.trade)
        ls.push({
          at: event.trade.endMs,
          price: +event.trade.exit,
          label: "出场",
          color: "#e89b37",
        });
    }
    return ls;
  }, [event, anchor, hidden, position.status, edit]);
  const fail = (e: unknown) => {
    tell("本机保存失败，请重试");
    p.report(String(e));
  };
  const change = (next: Layout, close = false) => {
    void p
      .persist(next)
      .then(() => {
        if (close) {
          modifying(false);
          open(undefined);
        }
        tell("");
      })
      .catch(fail);
  };
  const select = (f: string) => {
    if (!event && !p.returnFromBriefing) change({ ...layout, frame: f });
    setFrame({ symbol, token: target?.token, frame: f });
    open(undefined);
  };
  const fallback = () => p.engine.fallback("暂用专业图", resolutions[frame]);
  const clear = () => {
    modifying(false);
    open(undefined);
    editing(undefined);
    choose(undefined);
  };
  const leave = useRef<((ok: boolean) => void) | undefined>(undefined);
  const [parameters, modifying] = useState(false);
  const [discard, ask] = useState(false);
  const cancel = () => {
    if (edit || parameters) ask(true);
    else clear();
  };
  useImperativeHandle(ref, () => ({
    resolution: () => resolutions[frame],
    async flush() {
      await Promise.all([p.flush(), drawings.flush()]);
    },
    async back() {
      if (edit || panel || cursor || parameters) {
        cancel();
        return true;
      }
      if (p.engine.reason) {
        p.engine.restore();
        return true;
      }
      return false;
    },
    async canLeave() {
      if (!edit && !parameters) return true;
      ask(true);
      return new Promise((resolve) => {
        leave.current = resolve;
      });
    },
  }));
  useEffect(() => {
    clear();
    deleting(undefined);
    alerting(undefined);
    tell("");
    hide(false);
    loc.current = "";
    status({ status: "waiting", reason: "" });
  }, [key]);
  useEffect(() => {
    if (!visible) {
      open(undefined);
      alerting(undefined);
    }
  }, [visible]);
  useEffect(() => {
    if (!feed.fallback || !visible) return;
    if (
      feed.fallback === "该周期暂不可用" &&
      !event &&
      (!target?.resolution || target.symbol !== symbol) &&
      frames.length
    )
      select(frames[0]);
  }, [feed.fallback, visible]);
  useEffect(() => {
    if (
      !event ||
      anchor == null ||
      !page ||
      feed.stale ||
      !commands.current ||
      !visible
    )
      return;
    const token = key + ":" + locate;
    if (loc.current === token) return;
    if (page.bars[0].start > anchor && page.has_more && !feed.error) {
      if (!feed.loading) {
        status({ status: "locating", reason: "" });
        void feed.older(anchor);
      }
      return;
    }
    loc.current = token;
    const exact =
      !event.bar ||
      resolutions[frame] !== event.resolution ||
      page.bars.some(
        (b) => b.start === event.bar!.start && b.end === event.bar!.end,
      );
    const ok = exact && commands.current.locate(anchor, event.trade?.endMs);
    status({
      status: ok ? "located" : "missing",
      reason: !ok
        ? "该时段没有可核对的 K 线"
        : event.anchorKind === "approximate-time"
          ? "按记录时间近似定位"
          : "",
    });
  }, [key, page, feed.loading, feed.stale, locate, visible]);
  useEffect(() => {
    const saved = views.current.get(lineKey);
    const start =
      drawings.value?.reduce(
        (a, d) => Math.min(a, d.points[0].start),
        saved?.time ?? Infinity,
      ) ?? saved?.time;
    if (
      start &&
      page?.has_more &&
      page.bars[0].start > start &&
      !feed.stale &&
      !feed.loading &&
      !feed.error &&
      !event
    )
      void feed.older(start);
  }, [drawings.value, page?.revision_id, feed.stale]);
  function draw(count: number, d?: Drawing) {
    if (!page || feed.stale || !drawings.value || drawings.error) {
      tell(drawings.error || "正在核对本机画线");
      return;
    }
    const pt = d?.points[0],
      rows = page.bars;
    const selected =
      rows.find((b) => b.start === pt?.start) ||
      cursor?.bar ||
      rows.at(count === 2 ? -12 : -1) ||
      rows[0];
    choose({
      bar: selected,
      price: pt ? +pt.price : (cursor?.price ?? +selected.close),
    });
    editing({
      draft: d || {
        id: crypto.randomUUID(),
        points: [],
        original: [],
        binding: "",
      },
      count,
      index: 0,
    });
    open(undefined);
  }
  function saveLine(d: Drawing) {
    if (feed.stale || !page || !validDrawing(d, page)) {
      tell("行情已变化，请重新核对锚点");
      return;
    }
    void drawings
      .save([...(drawings.value || []).filter((x) => x.id !== d.id), d])
      .then(() => {
        clear();
        tell("");
      })
      .catch(fail);
  }
  const price = (v: string | number) => Number(v).toFixed(digits);
  const current =
    cursor && page?.bars.find((b) => b.start === cursor.bar.start);
  const move = (v?: Picked) => {
    if (!edit || v) choose(v);
  };
  const waiting = supported.filter(
    (s) => !s.hidden && !reads.table[studyKey(s)]?.parts,
  );
  const failure = waiting.find((s) => reads.table[studyKey(s)]?.error);
  const canAlert =
    !event && !feed.stale && !!page?.revision_id && symbol.startsWith("MWC:");
  const route = event ? "event:" + event.eventId : lineKey;
  return (
    <section
      hidden={!visible}
      className="mobile-chart mobile-controls lc"
      aria-label="图表"
      data-engine="light"
    >
      <MobileOverlaysProvider suspended={!visible}>
        <header className="lc-head">
          {p.returnFromBriefing && (
            <HeaderIconButton
              label="返回简报"
              icon={ArrowLeft}
              onClick={p.returnFromBriefing}
            />
          )}
          <button
            disabled={!!edit || !!event}
            className="lc-symbol"
            onClick={() => open("search")}
          >
            <b>
              {code}
              <ChevronDown />
            </b>
            <small>
              {frame} · {meta?.source_display || meta?.source || "行情"}
            </small>
          </button>
          <HeaderIconButton
            label="十字线"
            icon={Crosshair}
            active={!!cursor}
            disabled={!!edit}
            onClick={() =>
              cursor ? choose(undefined) : commands.current?.inspect()
            }
          />
          <HeaderIconButton
            label="指标"
            icon={ChartNoAxesCombined}
            active={!!supported.length}
            disabled={!!edit}
            onClick={() => open("studies")}
          />
          <HeaderIconButton
            label="画线"
            icon={Pencil}
            disabled={!!edit || !page || feed.stale}
            onClick={() => open("lines")}
          />
          <HeaderIconButton
            label="图表工具"
            icon={Ellipsis}
            disabled={!!edit}
            onClick={() => open("more")}
          />
        </header>
        {event && (
          <EventLocationSummary
            target={event}
            status={{ ...position, resolution: resolutions[frame] }}
            back={p.returnFromEvent}
            markersHidden={hidden}
            toggleMarkers={() => hide(!hidden)}
            locate={() => {
              loc.current = "";
              again((n) => n + 1);
            }}
            latest={() => {
              commands.current?.latest();
              status({ status: "latest", reason: "" });
            }}
          />
        )}
        <div className="lc-strip">
          <div>
            {[
              ...new Set([
                ...layout.favorites.filter((f) => frames.includes(f)),
                frame,
              ]),
            ].map((f) => (
              <button
                disabled={!!edit}
                key={f}
                aria-pressed={frame === f}
                onClick={() => select(f)}
              >
                {f}
              </button>
            ))}
          </div>
          <button disabled={!!edit} onClick={() => open("period")}>
            周期
            <ChevronDown />
          </button>
        </div>
        {bar && (
          <div className="lc-quotes" data-stale={!!feed.stale}>
            <div>
              <span>
                {displayLocalTime(bar.start)} · {displayOffset(bar.start)}
              </span>
              <span>
                {feed.stale
                  ? "上次行情"
                  : bar.time_closed === false || bar.end > Date.now()
                    ? "形成中"
                    : bar.source_confirmed
                      ? "已确认"
                      : "已收盘"}
              </span>
              <strong className={+bar.close >= +bar.open ? "pos" : "neg"}>
                {(+bar.close >= +bar.open ? "+" : "") +
                  ((+bar.close / +bar.open - 1) * 100).toFixed(2)}
                %
              </strong>
            </div>
            <div>
              {(
                [
                  ["open", "开"],
                  ["high", "高"],
                  ["low", "低"],
                  ["close", "收"],
                ] as const
              ).map(([k, label]) => (
                <span key={k}>
                  {label}
                  <b>{price(bar[k])}</b>
                </span>
              ))}
            </div>
          </div>
        )}
        <div className="lc-stage">
          {page && last ? (
            <Surface
              onLine={(d) => draw(d.points.length, d)}
              key={key}
              bars={page.bars}
              digits={digits}
              plots={plots}
              volume={layout.volume}
              focus={focus}
              drawings={trade.enabled ? [...lines, ...trade.lines] : lines}
              levels={trade.enabled ? [...levels, ...trade.levels] : levels}
              cursor={cursor}
              choose={move}
              commands={commands}
              away={setAway}
              older={() => {
                if (!feed.error) void feed.older();
              }}
              remember={(v) => views.current.set(route, v)}
              restore={views.current.get(route)}
              ready={() => {
                if (!feed.stale) {
                  feed.timing.current?.mark("画面可用");
                  feed.timing.current?.finish("ready");
                }
              }}
              interact={() => {
                if (position.status === "locating") {
                  loc.current = key + ":" + locate;
                  status({ status: "changed", reason: "已取消定位" });
                }
              }}
            />
          ) : (
            <div className="lc-loading">
              {feed.error || feed.fallback ? (
                <>
                  <p>{feed.error || feed.fallback}</p>
                  <Button onClick={feed.retry}>重试</Button>
                  <Button variant="ghost" onClick={fallback}>
                    用专业图打开
                  </Button>
                </>
              ) : (
                <span>正在读取行情…</span>
              )}
            </div>
          )}
          {away && (
            <button
              className="lc-latest"
              aria-label="回到最新"
              onClick={() => commands.current?.latest()}
            >
              <ChevronsRight />
            </button>
          )}
          {focus && (
            <button className="lc-reset" onClick={() => enlarge(undefined)}>
              恢复副图
            </button>
          )}
        </div>
        {notice && (
          <button className="lc-notice" onClick={() => tell("")}>
            {notice}
          </button>
        )}
        {page && feed.error && (
          <button className="lc-notice" onClick={feed.retry}>
            同步失败 · 点此重试
          </button>
        )}
        {edit && cursor && page ? (
          <Anchors
            edit={edit}
            update={editing}
            cursor={cursor}
            page={page}
            choose={choose}
            digits={digits}
            save={saveLine}
            cancel={cancel}
          />
        ) : cursor ? (
          <div className="lc-tools">
            <b>{price(cursor.price)}</b>
            <Button
              variant="ghost"
              onClick={() => draw(1)}
              disabled={feed.stale}
            >
              水平线
            </Button>
            {canAlert && (
              <Button
                variant="ghost"
                onClick={() => alerting({ price: price(cursor.price) })}
              >
                告警
              </Button>
            )}
            {canAlert && !cursor.pane && (
              <Button
                variant="ghost"
                onClick={() =>
                  trade.draft([
                    {
                      start: cursor.bar.start,
                      price: price(cursor.price),
                      field: "price",
                    },
                  ])
                }
              >
                计划
              </Button>
            )}
            <button aria-label="退出十字线" onClick={() => choose(undefined)}>
              <X />
            </button>
          </div>
        ) : null}
        {(supported.length > 0 || layout.volume) && (
          <div className="lc-values">
            {layout.volume && (
              <button onClick={() => open("studies")}>
                {volumeLabel(page, meta)} {bar?.volume ?? "—"}
              </button>
            )}
            {plots.map((o) => (
              <button key={o.study.id} onClick={() => open("studies")}>
                {o.study.name}
                {plots.filter((x) => x.study.name === o.study.name).length > 1
                  ? " (" +
                    Object.values(o.study.params).slice(0, 3).join(",") +
                    ")"
                  : ""}{" "}
                <b>
                  {studyReadout(o, page?.bars || [], current || last, digits)}
                </b>
              </button>
            ))}
            {waiting.length > 0 && (
              <button
                onClick={() => (failure ? reads.retry() : open("studies"))}
              >
                {failure
                  ? failure.name + " · 重试"
                  : waiting.length + " 项计算中"}
              </button>
            )}
          </div>
        )}
        {trade.enabled && (
          <button className="lc-account" onClick={trade.layers}>
            {trade.badge}
          </button>
        )}
        <div className="lc-foot">
          <ChartCredit />
          {feed.loading && <small>读取历史…</small>}
        </div>
        {trade.sheet}
        {alert && meta && page && (
          <ChartAlerts
            symbol={symbol}
            frame={frame}
            page={page}
            meta={meta}
            price={alert.price}
            online={active && !feed.stale}
            close={() => alerting(undefined)}
            report={tell}
          />
        )}
        {panel === "search" && (
          <Search
            profile={profile}
            online={online}
            close={() => open(undefined)}
            pick={(ticker) => {
              p.rememberSymbol(ticker);
              open(undefined);
            }}
          />
        )}
        {panel && panel !== "search" && (
          <MobileSheet
            title={tools[panel]}
            fullHeight={panel === "studies"}
            close={() => (parameters ? ask(true) : open(undefined))}
          >
            {panel === "period" && (
              <Periods
                layout={layout}
                frames={frames}
                frame={frame}
                change={change}
                select={select}
              />
            )}
            {panel === "studies" &&
              (catalog.error ? (
                <Button onClick={catalog.retry}>重试加载指标</Button>
              ) : (
                <Studies
                  modifying={modifying}
                  layout={layout}
                  catalog={catalog.value}
                  change={change}
                  focus={focus}
                  enlarge={(id) => {
                    enlarge(id);
                    open(undefined);
                  }}
                  fallback={fallback}
                  amountLabel={volumeLabel(page, meta)}
                  available={!!page?.bars.some((b) => b.volume != null)}
                />
              ))}
            {panel === "lines" && (
              <div className="lc-list">
                <div className="lc-tools">
                  <Button variant="outline" onClick={() => draw(1)}>
                    <Minus />
                    水平线
                  </Button>
                  <Button variant="outline" onClick={() => draw(2)}>
                    <TrendingUp />
                    趋势线
                  </Button>
                </div>
                {drawings.value?.map((d) => (
                  <div className="lc-row" key={d.id}>
                    <button
                      className="lc-grow"
                      onClick={() => draw(d.points.length, d)}
                    >
                      <b>
                        {d.points.length === 2 ? "趋势线" : "水平线"}
                        {!lines.includes(d) && " · 待核对"}
                      </b>
                      <small>
                        {d.points.map((pt) => pt.price).join(" → ")}
                      </small>
                    </button>
                    {canAlert && lines.includes(d) && (
                      <Button
                        variant="ghost"
                        onClick={() => {
                          open(undefined);
                          trade.draft(d.points);
                        }}
                      >
                        用于计划
                      </Button>
                    )}
                    <button aria-label="删除画线" onClick={() => deleting(d)}>
                      <Trash2 />
                    </button>
                  </div>
                ))}
              </div>
            )}
            {panel === "more" && (
              <div className="lc-list">
                <button className="lc-row" onClick={()=>window.location.assign("/m/practice?"+new URLSearchParams({symbol:page?.symbol||code||"",frame}))}>历史复盘</button>
                <button
                  className="lc-row"
                  onClick={() => {
                    feed.retry();
                    open(undefined);
                  }}
                >
                  <RefreshCw />
                  刷新行情
                </button>
                <button
                  className="lc-row"
                  disabled={!canAlert && !trade.enabled}
                  onClick={() => {
                    open(undefined);
                    trade.layers();
                  }}
                >
                  交易图层 · {trade.enabled ? "已开启" : "关闭"}
                </button>
                <button
                  className="lc-row"
                  onClick={() => {
                    open(undefined);
                    alerting({});
                  }}
                  disabled={!canAlert}
                >
                  价格告警
                </button>
                <button className="lc-row" onClick={fallback}>
                  <ChartCandlestick />
                  用专业图打开
                </button>
              </div>
            )}
          </MobileSheet>
        )}
        {remove && (
          <MobileConfirm
            title="删除这条画线？"
            description="已复制到交易计划的内容不会受影响。"
            actionLabel="删除"
            cancelLabel="取消"
            onAccept={() =>
              void drawings
                .save((drawings.value || []).filter((x) => x.id !== remove.id))
                .then(() => deleting(undefined))
                .catch(fail)
            }
            onClose={() => deleting(undefined)}
          />
        )}
        {discard && (
          <MobileConfirm
            title={parameters ? "放弃未应用的参数？" : "放弃未保存的画线？"}
            description="已保存的设置不会改变。"
            actionLabel="放弃"
            cancelLabel="继续编辑"
            onAccept={() => {
              clear();
              ask(false);
              leave.current?.(true);
            }}
            onClose={() => {
              ask(false);
              leave.current?.(false);
            }}
          />
        )}
      </MobileOverlaysProvider>
    </section>
  );
});
