import { useState, useEffect, useMemo } from "react";
import { useLocation } from "react-router-dom";
import { api, setCsrf, errorMessage } from "../../api";
import { TradingEnvironment } from "../trading/environment";
import TradingPage from "../trading/TradingPage";
import { SimulationClient, createSession } from "./client";
import "./simulation.css";

export default function SimulationPage({ id }: { id?: string }) {
  const [revision, update] = useState(0),
    [busy, setBusy] = useState(false),
    [message, report] = useState(""),
    [ready, setReady] = useState(false);
  const [ticket, select] = useState(""),
    [expanded, toggle] = useState(false);
  const client = useMemo(
    () => new SimulationClient(id ?? "", (v) => update(v.version)),
    [id],
  );
  const view = client.view,
    q = view?.state.snapshot.quotes?.EURUSD,
    orders = view?.state.snapshot.orders ?? [];
  const location = useLocation();
  useEffect(() => {
    client.closed = false;
    let stopped = false;
    async function load() {
      try {
        const auth = await api<{ csrf: string }>("/session");
        if (stopped) return;
        setCsrf(auth.csrf);
        if (id) await client.refresh();
        setReady(true);
      } catch (e) {
        if (!stopped) report(errorMessage(e));
      }
    }
    void load();
    const timer = setInterval(() => {
      if (id && !document.hidden && !client.pending)
        void client.refresh().catch((e) => report(errorMessage(e)));
    }, 8000);
    return () => {
      stopped = true;
      client.closed = true;
      clearInterval(timer);
    };
  }, [client, id]);
  async function act(action: string, params: Record<string, string> = {}) {
    setBusy(true);
    report("");
    try {
      if (action === "create") {
        window.location.assign(
          "/m/simulation/" +
            (await createSession(params.sample)) +
            "/trading?tab=plans",
        );
        return;
      }
      const result = await client.action(action, params);
      if (result.trace?.length)
        report(
          result.trace.length +
            " 步 · " +
            result.actions?.length +
            " 条模拟指令",
        );
    } catch (e) {
      report(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  useEffect(()=>{
    const body=document.querySelector<HTMLElement>(".simulation-body");if(!body)return;
    const observer=new ResizeObserver(([entry])=>body.style.setProperty("--oms-viewport",entry.contentRect.height+"px"));
    observer.observe(body);return ()=>observer.disconnect();
  },[!!view]);
  const active = view?.status === "active";
  return (
    <div
      className="mobile-app"
      data-theme={
        matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"
      }
    >
      <main id="mobile-main" className="simulation-workspace">
        <div className="simulation-controls">
          <div>
            <strong>虚拟验证 · 不向券商发单</strong>
            <a href="/m/trading">退出</a>
          </div>
          {message && <p role="status">{message}</p>}
          {!id && ready && (
            <>
              <h2>闭市模拟</h2>
              <p>EURUSD · H1 · 10,000 USD · 合成报价</p>
              {["empty", "buy", "sell"].map((sample, i) => (
                <button
                  disabled={busy}
                  key={sample}
                  onClick={() => void act("create", { sample })}
                >
                  {["空白账户", "做多样例", "做空样例"][i]}
                </button>
              ))}
            </>
          )}
          {view && (
            <>
              <div>
                <time>
                  {new Date(view.at)
                    .toISOString()
                    .slice(5, 19)
                    .replace("T", " ")}{" "}
                  UTC
                </time>
                <button
                  onClick={() => toggle(!expanded)}
                  aria-expanded={expanded}
                >
                  {expanded ? "收起" : "模拟控制"}
                </button>
              </div>
              {expanded && (
                <>
                  <small>
                    {id} · v{revision}
                  </small>
                  <div>
                    EURUSD　{q?.bid} / {q?.ask}　每跳 0.00001
                  </div>
                  {active && (
                    <fieldset disabled={busy}>
                      {["down", "up", "bar", "day", "week"].map((unit, i) => (
                        <button
                          key={unit}
                          onClick={() => void act("advance", { unit })}
                        >
                          {["−1 跳", "+1 跳", "下一柱", "+1 日", "+1 周"][i]}
                        </button>
                      ))}
                      <form
                        key={revision}
                        onSubmit={(e) => {
                          e.preventDefault();
                          const data = new FormData(e.currentTarget);
                          void act("quote", {
                            bid: String(data.get("bid")),
                            ask: String(data.get("ask")),
                          });
                        }}
                      >
                        <input
                          aria-label="Bid"
                          name="bid"
                          defaultValue={q?.bid}
                        />
                        <input
                          aria-label="Ask"
                          name="ask"
                          defaultValue={q?.ask}
                        />
                        <button>发送报价</button>
                      </form>
                      {orders.length > 0 && (
                        <>
                          <select
                            aria-label="目标票"
                            value={ticket}
                            onChange={(e) => select(e.target.value)}
                          >
                            <option value="">选择目标票</option>
                            {orders.map((o) => (
                              <option key={o.ticket} value={o.ticket}>
                                {o.order_type} · {o.ticket.slice(0, 8)}
                              </option>
                            ))}
                          </select>
                          {["entry", "protect", "sl", "tp"].map((target, i) => (
                            <button
                              key={target}
                              disabled={
                                !orders.some((o) => o.ticket === ticket)
                              }
                              onClick={() =>
                                void act("target", { target, ticket })
                              }
                            >
                              {["入场", "保本", "止损", "止盈"][i]}
                            </button>
                          ))}
                        </>
                      )}
                    </fieldset>
                  )}
                  {view.status !== "ended" && (
                    <>
                      <button
                        disabled={busy}
                        onClick={() => void act(active ? "pause" : "resume")}
                      >
                        {active ? "暂停" : "继续"}
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => {
                          if (confirm("结束后仅能查看，确定结束模拟？"))
                            void act("end");
                        }}
                      >
                        结束
                      </button>
                    </>
                  )}
                  <a href="/m/simulation">新会话</a>
                  {busy && " 正在模拟…"}
                </>
              )}
            </>
          )}
        </div>
        {view && (
          <TradingEnvironment.Provider
            value={{ ...client.environment, revision }}
          >
            <div className="simulation-body">
              <TradingPage
                session={client.session}
                target={new URLSearchParams(location.search)}
                online={active}
                openChart={() => report("此处仅支持模拟行情")}
              />
            </div>
          </TradingEnvironment.Provider>
        )}
      </main>
    </div>
  );
}
