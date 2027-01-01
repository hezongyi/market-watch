import { useState, useEffect, useMemo } from "react";
import { useLocation } from "react-router-dom";
import { api, errorMessage, setCsrf } from "../../api";
import { dateTimeInput, wallTimeCandidates } from "../../time/chartTime";
import { displayTime, displayZone } from "../displayTime";
import TradingPage from "../trading/TradingPage";
import { TradingEnvironment } from "../trading/environment";
import type { ExitLinePoint } from "../trading/trading";
import CandleSurface from "../trading/CandleSurface";
import { SimulationClient, type Practice } from "./client";
import "./simulation.css";

const endpoint = "/trading/practice";
const frames = ["H1", "H4", "D1"];
type Catalog = {
  sources: { id: string; symbol: string; start: number; end: number }[];
  sessions: (Practice & { id: string; status: string })[];
};
const link = (id: string) => "/m/practice/" + id + "/trading";
export default function PracticePage({ id }: { id?: string }) {
  const [catalog, load] = useState<Catalog>(),
    [index, choose] = useState(0),
    [date, change] = useState(""),
    [balance, fund] = useState(10000);
  const [frame, period] = useState("H1"),
    [revision, update] = useState(0),
    [busy, lock] = useState(false),
    [blocked, block] = useState(false),
    [error, warn] = useState("");
  const [lines, draw] = useState<Record<string, ExitLinePoint[]>>({});
  const [tab, select] = useState("overview");
  const [playing, play] = useState(false);
  const location = useLocation();
  const client = useMemo(
    () => new SimulationClient(id || "", (v) => update(v.version), endpoint),
    [id],
  );
  const view = client.view,
    config = view?.playback,
    src = catalog?.sources[index];
  const zone = displayZone();
  useEffect(() => {
    client.closed = false;
    let closed = false;
    async function start() {
      const session = await api<{ csrf: string }>("/session");
      if (closed) return;
      setCsrf(session.csrf);
      if (id) {
        await client.refresh();
        if (!closed && client.view?.playback) {
          period(client.view.playback.frame);
          draw(client.view.playback.lines || {});
          select(client.view.playback.tab || "overview");
        }
      } else {
        const result = await api<Catalog>(endpoint);
        if (closed) return;
        load(result);
        const query = new URLSearchParams(location.search);
        const i = result.sources.findIndex(
          (s) => s.symbol === query.get("symbol"),
        );
        choose(Math.max(i, 0));
        const f = query.get("frame");
        if (f && frames.includes(f)) period(f);
      }
    }
    void start().catch((e) => !closed && warn(errorMessage(e)));
    return () => {
      closed = true;
      client.closed = true;
    };
  }, [client, id]);
  useEffect(() => {
    if (!src) return;
    change(
      dateTimeInput(
        Math.floor((src.end - 86400000) / 60000) * 60000,
        zone,
      ).slice(0, 16),
    );
  }, [src]);
  useEffect(() => {
    const el = document.querySelector<HTMLElement>(".simulation-body");
    if (!el) return;
    const observer = new ResizeObserver(([entry]) =>
      el.style.setProperty("--oms-viewport", entry.contentRect.height + "px"),
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [!!view]);
  async function act(action: string, parent?: string) {
    if (busy || blocked) return;
    lock(true);
    warn("");
    try {
      if (parent) {
        const r = await api<{ session_id: string }>(endpoint, {
          action: "create",
          params: { parent },
          version: 0,
          idempotency_key: crypto.randomUUID(),
        });
        window.location.assign(link(r.session_id));
        return;
      }
      if (action === "create" && src) {
        const times = wallTimeCandidates(date, zone);
        if (times.length !== 1 || times[0] <= src.start || times[0] > src.end)
          throw Error("时间不在可用范围或有夏令时歧义");
        const r = await api<{ session_id: string }>(endpoint, {
          action,
          version: 0,
          idempotency_key: crypto.randomUUID(),
          params: { at: times[0], frame, source: src.id, balance },
        });
        window.location.assign(link(r.session_id));
        return;
      }
      const layout = { frame, lines, tab };
      await client.action(
        action,
        action === "advance"
          ? { unit: frame, layout }
          : action === "pause"
            ? { layout }
            : {},
      );
    } catch (e) {
      play(false);
      warn(errorMessage(e));
      await client.refresh().catch(() => {});
    } finally {
      lock(false);
    }
  }
  useEffect(() => {
    if (blocked || document.hidden || view?.status !== "active") {
      play(false);
      return;
    }
    if (!playing || busy) return;
    const timer = setTimeout(() => {
      if (!document.hidden && !client.pending) void act("advance");
      else play(false);
    }, 1200);
    return () => clearTimeout(timer);
  }, [playing, blocked, busy, revision, frame]);
  useEffect(() => {
    const stop = () => play(false);
    document.addEventListener("visibilitychange", stop);
    return () => document.removeEventListener("visibilitychange", stop);
  }, []);
  const bars = view?.bars[frame] || [];
  const picker = (
    <select
      aria-label="复盘周期"
      value={frame}
      disabled={busy || blocked}
      onChange={(e) => {
        play(false);
        period(e.target.value);
      }}
    >
      {frames.map((f) => (
        <option key={f}>{f}</option>
      ))}
    </select>
  );
  const chart = (
    <div className="practice-chart">
      <p>
        {config?.symbol} · {frame} · 仅显示已收盘柱
      </p>
      {bars.length ? (
        <div className="validation-plot">
          <CandleSurface
            key={frame}
            digits={5}
            levels={[]}
            bars={bars}
            points={lines[frame]}
            anchor
            fail={() => warn("图表暂不可用")}
            select={(cursor) => {
              if (view?.status !== "active" || !cursor || !cursor.bar.complete)
                return;
              play(false);
              const point: ExitLinePoint = {
                start: cursor.bar.start,
                price: cursor.price.toFixed(5),
                field: "price",
              };
              draw((old) => {
                const points = old[frame] || [];
                return {
                  ...old,
                  [frame]:
                    points.length === 1 && points[0].start !== point.start
                      ? [points[0], point].sort((a, b) => a.start - b.start)
                      : [point],
                };
              });
            }}
          />
        </div>
      ) : (
        <p>当前周期暂无已收盘柱</p>
      )}
      <small>点选两根完整柱画线。缺连续双边报价，仅供观察和草稿练习。</small>
    </div>
  );
  return (
    <div
      className="mobile-app practice-app"
      data-theme={
        matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"
      }
    >
      <main id="mobile-main" className="simulation-workspace">
        <header className="simulation-controls">
          <div>
            <strong>历史复盘 · 虚拟账户</strong>
            <a href={id ? "/m/practice" : "/m/more"}>
              {id ? "复盘记录" : "返回更多"}
            </a>
          </div>
          {error && <p role="alert">{error}</p>}
          {view && config && (
            <div>
              <time>{displayTime(view.at)}</time>
              <span>
                {config.parent ? "事后对照 · " : ""}
                {config.symbol} · M1 Bid
              </span>
            </div>
          )}
        </header>
        {catalog && !id && (
          <section className="practice-home mobile-controls">
            <h2>新建复盘</h2>
            {src ? (
              <>
                <label>
                  行情版本
                  <select
                    value={index}
                    onChange={(e) => choose(+e.target.value)}
                  >
                    {catalog.sources.map((s, i) => (
                      <option key={s.id} value={i}>
                        {s.symbol} · {s.id.slice(0, 8)}
                      </option>
                    ))}
                  </select>
                </label>
                <small>
                  {displayTime(src.start)} 至 {displayTime(src.end)}
                </small>
                <label>
                  历史起点 · {zone}
                  <input
                    type="datetime-local"
                    value={date}
                    onChange={(e) => change(e.target.value)}
                  />
                </label>
                <label>周期{picker}</label>
                <label>
                  初始资金 USD
                  <input
                    type="number"
                    min="1"
                    max="10000000"
                    value={balance}
                    onChange={(e) => fund(+e.target.value)}
                  />
                </label>
                <p>
                  分钟柱练习 ·
                  可观察走势、画线、制定草稿。无连续双边报价时不模拟成交。
                </p>
                <button disabled={busy} onClick={() => void act("create")}>
                  新建复盘
                </button>
              </>
            ) : (
              <p>没有可用的已发布历史行情。</p>
            )}
            <h2>复盘记录</h2>
            {!catalog.sessions.length && <small>暂无记录</small>}
            {catalog.sessions.map((s) => (
              <div key={s.id}>
                <a style={{ display: "block" }} href={link(s.id)}>
                  {s.parent ? "事后对照 · " : "首次演练 · "}
                  {s.status === "ended" ? "查看结果" : "继续复盘"} · {s.symbol}{" "}
                  {s.frame}
                  <br />
                  {displayTime(s.at)}
                </a>
                {s.status === "ended" && (
                  <button
                    disabled={busy}
                    onClick={() => void act("create", s.id)}
                  >
                    从原起点重做 · 事后对照
                  </button>
                )}
              </div>
            ))}
          </section>
        )}
        {view && config && (
          <TradingEnvironment.Provider
            value={{ ...client.environment, revision }}
          >
            <div className="simulation-body">
              <TradingPage
                session={client.session}
                target={new URLSearchParams(location.search)}
                online={view.status === "active"}
                openChart={() => warn("请在图表标签查看历史行情")}
                practice={{
                  tab: config.tab,
                  select,
                  chart,
                  block,
                  result: (
                    <p className="trading-notice">
                      观察练习 · 缺少连续双边报价，成交与盈亏无法判断。
                    </p>
                  ),
                }}
              />
            </div>
            <footer className="simulation-controls practice-footer">
              {view.status === "active" ? (
                <div>
                  {picker}
                  <button
                    disabled={busy || blocked}
                    onClick={() => void act("advance")}
                  >
                    下一根
                  </button>
                  <button disabled={blocked} onClick={() => play(!playing)}>
                    {playing ? "暂停播放" : "播放"}
                  </button>
                  <button
                    disabled={blocked || busy}
                    onClick={() => {
                      play(false);
                      void act("pause");
                    }}
                  >
                    保存暂停
                  </button>
                </div>
              ) : view.status === "paused" ? (
                <div>
                  <button disabled={busy} onClick={() => void act("resume")}>
                    继续复盘
                  </button>
                  <button
                    disabled={busy}
                    onClick={() => {
                      if (confirm("结束后只能查看结果，确定结束？"))
                        void act("end");
                    }}
                  >
                    结束复盘
                  </button>
                </div>
              ) : (
                <p>复盘已结束</p>
              )}
            </footer>
          </TradingEnvironment.Provider>
        )}
      </main>
    </div>
  );
}
