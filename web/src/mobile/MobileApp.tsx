import {CandleProvider} from "./candlePalette";
import { DisplayPreferences, useMobileDisplay } from "./displayPreferences";
import { alertChartTarget, EventChartNavigation, type AlertChartTarget } from "./alertChartTarget";
import type { AlertEvent } from "../advanced/chartAlerts";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { Bell, CandlestickChart, ChevronRight, ArrowLeftRight, Ellipsis, List } from "lucide-react";
import { api, ApiError, errorMessage, setCsrf } from "../api";
import ChartHost,{useEngine} from "./ChartHost";
import { type MobileChartHandle } from "./MobileChart";
import {
  allowSession,
  clearOrigin,
  lastProfile,
  locallySignedOut,
  rememberProfile,
  readSnapshot,
  writeSnapshot,
  profileFor,
  expireProfile,
  profileActive,
  type Profile,
} from "./cache";
import { useMobileShell } from "./shell";
import { mobileMarket, type MobileMarket } from "./market";
import WatchPage from "./WatchPage";
import DataPage from "./DataPage";
import { TradingSession } from "./trading/trading";
import type { ArchivedTrade } from "./trading/ArchivePanel";
import TradingPage from "./trading/TradingPage";
import { readPlanRoute } from "./trading/planRoute";
import { logEvent, logFailure, setLogProfile } from "./logs";
import AlertsPage from "./AlertsPage";
import MorePage from "./MorePage";
import LoginPage, { type LoginError, type LoginIntent } from "./LoginPage";
import { Button } from "./components/ui/button";
import { MOBILE_OVERLAYS } from "./WatchOverlays";
import { useMobileNotices } from "./notices";
import { ChartEmpty } from "./ChartState";
import { mobileChartPreparation } from "./chartPreparation";

type Series = {
  ticker: string;
  symbol?: string;
  display_symbol?: string;
  description?: string;
  name?: string;
  kind?: string;
  series_kind?: string;
};
const pages = [
  { path: "/", label: "自选", Icon: List },
  { path: "/chart", label: "图表", Icon: CandlestickChart },
  { path: "/trading", label: "交易", Icon: ArrowLeftRight },
  { path: "/alerts", label: "告警", Icon: Bell },
  { path: "/more", label: "更多", Icon: Ellipsis },
];
export default function MobileApp({startup}: {startup?:ReturnType<typeof TradingSession.lastSession>} = {}) {
  const navigate = useNavigate(),
    location = useLocation();
  const [profile, setProfile] = useState<Profile>(),
    [state, setState] = useState<"loading" | "login" | "online" | "offline">(
      "loading",
    );
  const display = useMobileDisplay(profile, state === "online");
  const [password, setPassword] = useState(""),
    [busy, setBusy] = useState(false);
  const [loginError, setLoginError] = useState<LoginError>();
  const [loginIntent, setLoginIntent] = useState<LoginIntent>();
  const [checking, setChecking] = useState(false);
  const [symbol, setSymbol] = useState("");
  const tradingVisible = location.pathname === "/trading" || !!readPlanRoute(location.pathname);
  // Mount unrelated tabs after the cached trading view has painted. Once
  // mounted keep them alive to preserve their scroll and selection state.
  const [backgroundReady, setBackgroundReady] = useState(!tradingVisible);
  useEffect(()=>{
    if(backgroundReady || !profile)return;
    if(!tradingVisible){setBackgroundReady(true);return;}
    let second=0;
    const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>setBackgroundReady(true));});
    return ()=>{ cancelAnimationFrame(first); cancelAnimationFrame(second); };
  },[tradingVisible,profile,backgroundReady]);
  const eventId = location.pathname === "/chart" ? new URLSearchParams(location.search).get("event") : null;
  const [eventTarget, setEventTarget] = useState<AlertChartTarget>();
  const [eventError, setEventError] = useState("");
  const [eventRetry, setEventRetry] = useState(0);
  const eventReturn = useRef<{ path: string; symbol:string; target?:typeof chartTarget; restore(): void } | undefined>(undefined);
  const eventActive = useRef(false);
  const [chartTarget, setChartTarget] = useState<{ symbol: string; resolution: string; token: number }>();
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [chartOpened, setChartOpened] = useState(false);
  const [firstWatchSymbol, setFirstWatchSymbol] = useState("");
  const [createAlert, setCreateAlert] = useState<{ticker:string}>();
  const [records, setRecords] = useState(false);
  const [notificationPath, setNotificationPath] = useState<string>();
  // Register before the native hello reply. A pending entry survives login and never discards a form.
  useEffect(() => {
    const receive = (event: Event) => {
      const path = (event as CustomEvent).detail;
      if (typeof path === "string" && /^\/(alerts\?(signal=[A-Za-z0-9_-]{1,36}|records=(alerts|system))|more\?(panel=notifications|briefing=[a-f0-9-]{36}))$/.test(path))
        setNotificationPath(path);
    };
    addEventListener("mw-mobile-notification", receive);
    return () => removeEventListener("mw-mobile-notification", receive);
  }, []);
  const notices = useMobileNotices(profile, state === "online");
  const [connection, setConnection] = useState<MobileMarket>();
  const chart = useRef<MobileChartHandle>(null),
    generation = useRef(0),
    session = useRef<AbortController | undefined>(undefined),
    sessionAllowed = useRef(false),
    signingOut = useRef(false);
  const verifiedSubject = useRef<string | undefined>(undefined);
  const verified = Boolean(profile && verifiedSubject.current === profile.subject);
  useLayoutEffect(() => setLogProfile(profile), [profile?.origin, profile?.subject, profile?.generation]);
  const report = useCallback((value: string) => logEvent({module:"应用",action:"运行反馈",message:value,level:"warning"}), []);
  const scopedReports = useMemo(() => {
    const target = profile || profileFor(window.location.origin, "anonymous");
    return Object.fromEntries(["图表", "自选", "数据", "告警", "更多", "行情"].map(module => [module, (value: string) => logFailure(module, "运行反馈", value, undefined, target)]));
  }, [profile?.origin, profile?.subject, profile?.generation]);
  const initialTrading = useRef<TradingSession | undefined>(undefined);
  const tradingSession = useMemo(() => initialTrading.current && initialTrading.current.profile === profile
    ? initialTrading.current : new TradingSession(profile), [profile?.origin, profile?.subject, profile?.generation]);
  useEffect(() => { initialTrading.current = undefined; }, [tradingSession]);
  const engine=useEngine(profile,chart,symbol,chartTarget?.token);
  const preparation = useMemo(() => profile && verified && engine.actual==="professional"
    ? mobileChartPreparation(profile) : undefined,
    [profile?.origin, profile?.subject, profile?.generation, verified, engine.actual]);
  useEffect(() => {
    if (!preparation) return;
    return () => preparation.dispose();
  }, [preparation]);
  useEffect(() => {
    if (!preparation) return;
    const visibility = () => preparation.visibility(document.hidden || state !== "online");
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => document.removeEventListener("visibilitychange", visibility);
  }, [preparation, state]);
  useEffect(() => {
    preparation?.update(symbol, firstWatchSymbol, location.pathname === "/chart");
  }, [preparation, symbol, firstWatchSymbol, location.pathname]);
  const navigation = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const nav = navigation.current;
    if (!nav) return;
    const measure = () =>
      nav.parentElement?.style.setProperty(
        "--mobile-nav-height",
        `${nav.getBoundingClientRect().height}px`,
      );
    measure();
    const observer = new ResizeObserver(measure);
    // Safe-area padding changes the nav border box even when its content stays fixed.
    observer.observe(nav, { box: "border-box" });
    return () => observer.disconnect();
  }, [Boolean(profile), state === "login"]);
  const loginVisible = useRef(false);
  loginVisible.current = !profile;
  const cachedPageHasProfile = useRef(false);
  cachedPageHasProfile.current =
    ["/", "/data"].includes(location.pathname) && Boolean(profile);
  useEffect(() => {
    if (!profile || !verified) {
      setConnection(undefined);
      return;
    }
    const value = mobileMarket(scopedReports["行情"]);
    setConnection(value);
    return () => {
      void value.dispose().catch(() => {});
    };
  }, [profile?.origin, profile?.subject, profile?.generation, verified, scopedReports]);
  const flush = useCallback(async () => {
    await chart.current?.flush();
  }, []);
  const shell = useMobileShell(
    flush,
    () =>
      password.length > 0 ||
      Boolean(document.querySelector('[data-mobile-dirty="true"]')),
    theme,
  );
  useEffect(() => {
    if (!notificationPath || !verified || state !== "online") return;
    let active = true, running = false;
    const enter = async () => {
      if (running || document.querySelector(MOBILE_OVERLAYS) || password) return;
      running = true;
      try {
        if (location.pathname === "/chart" && chart.current && !(await chart.current.canLeave())) {
          if (active) setNotificationPath(undefined);
          return;
        }
        await flush();
        if (active && !document.querySelector(MOBILE_OVERLAYS)) {
          setRecords(false);
          navigate(notificationPath);
          setNotificationPath(undefined);
        }
      } catch (error) {
        if (active) { report(String(error)); setNotificationPath(undefined); }
      }
      finally { running = false; }
    };
    void enter();
    const timer = setInterval(() => void enter(), 400);
    return () => { active = false; clearInterval(timer); };
  }, [notificationPath, verified, state, password, location.pathname, flush, navigate, report]);
  const restore = async (
    value: Profile,
    active = () => profileActive(value),
  ) => {
    const [selected, appearance] = await Promise.all([
      readSnapshot<string>(value, "chart-selection"),
      readSnapshot<"dark" | "light">(value, "theme"),
    ]);
    if (!active()) return;
    // Explicit event navigation wins over a late startup preference read.
    if (!eventActive.current) setSymbol(selected?.value || "");
    setTheme(appearance?.value || "dark");
  };
  const refresh = useCallback(async () => {
    if (signingOut.current) return;
    setBusy(false);
    setChecking(true);
    const token = ++generation.current;
    session.current?.abort();
    const controller = new AbortController();
    session.current = controller;
    try {
      if (
        !sessionAllowed.current &&
        (await locallySignedOut(window.location.origin).catch(() => false))
      ) {
        if (token === generation.current) setState("login");
        return;
      }
      if (token !== generation.current || controller.signal.aborted) return;
      const result = await api("/session", undefined, controller.signal);
      if (token !== generation.current) return;
      setCsrf(result.csrf);
      const firstSession = verifiedSubject.current !== result.subject;
      verifiedSubject.current = result.subject;
      const value = profileFor(window.location.origin, result.subject);
      setProfile(value);
      setState("online");
      try {
        await rememberProfile(value.origin, value.subject, value);
        if (firstSession) await restore(
          value,
          () => token === generation.current && profileActive(value),
        );
      } catch {
        if (token === generation.current)
          report("本机存储不可用，当前更改可能无法记住");
      }
    } catch (error) {
      if (token !== generation.current || controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) {
        verifiedSubject.current = undefined;
        try {
          await expireProfile(window.location.origin);
        } catch {
          report("会话过期，本机离线身份清除失败");
        }
        if (token !== generation.current || controller.signal.aborted) return;
        setCsrf("");
        setProfile(undefined);
        setState("login");
        if (!loginVisible.current) setPassword("");
      } else {
        setState("offline");
        // Watch and Data show cached/offline status inline. Keep their headers
        // clear of duplicate notices for background network failures.
        if (loginVisible.current) {
          setLoginError({
            message:
              error instanceof TypeError
                ? "请检查网络和服务器地址，然后重试。"
                : errorMessage(error),
          });
        } else if (!(
          error instanceof TypeError && cachedPageHasProfile.current
        ))
          report(String(error));
      }
    } finally {
      if (token === generation.current) setChecking(false);
    }
  }, [report]);
  useEffect(() => {
    let active = true;
    const startupGeneration = generation.current;
    void (async () => {
      try {
        const origin = window.location.origin;
        const initial = tradingVisible ? await (startup ?? TradingSession.lastSession(origin)).catch(()=>undefined) : undefined;
        if (!active || startupGeneration !== generation.current) return;
        const previous = tradingVisible ? initial?.session.profile : await lastProfile(origin);
        if (active && startupGeneration === generation.current && previous && profileActive(previous)) {
          if (initial?.session.accounts.length) {
            initialTrading.current = initial.session;
            display.prime(previous, initial.timezone);
            if (initial.theme === "light" || initial.theme === "dark") setTheme(initial.theme);
          }
          setProfile(previous);
          if(!initial?.session.accounts.length)await restore(previous, () => active && profileActive(previous));
          else void restore(previous, () => active && profileActive(previous)).catch(()=>report("本机缓存暂不可用"));
        }
      } catch {
        if (active) report("本机缓存暂不可用");
      }
      if (active) void refresh();
    })();
    const expire = () => {
      if (signingOut.current) return;
      verifiedSubject.current = undefined;
      void expireProfile(window.location.origin).catch(() => report("会话过期，本机离线身份清除失败"));
      ++generation.current;
      session.current?.abort();
      setCsrf("");
      setProfile(undefined);
      setState("login");
      setPassword("");
      setChartOpened(false);
    eventReturn.current=undefined;eventActive.current=false;setEventTarget(undefined);setEventError("");
      setBusy(false);
      setChecking(false);
      setLoginIntent(undefined);
      setLoginError(undefined);
    };
    const foreground = () => {
      if (!document.hidden) void refresh();
    };
    const offline = () => {
      if (loginVisible.current || signingOut.current) return;
      // Invalidate an in-flight session response so it cannot restore a false
      // online state after the OS has reported loss of connectivity.
      ++generation.current;
      session.current?.abort();
      setState((current) => current === "online" ? "offline" : current);
      setChecking(false);
    };
    addEventListener("mw-session-expired", expire);
    addEventListener("online", refresh);
    addEventListener("offline", offline);
    document.addEventListener("visibilitychange", foreground);
    return () => {
      active = false;
      ++generation.current;
      session.current?.abort();
      removeEventListener("mw-session-expired", expire);
      removeEventListener("online", refresh);
      removeEventListener("offline", offline);
      document.removeEventListener("visibilitychange", foreground);
    };
  }, [refresh, report]);
  useEffect(() => {
    if (location.pathname === "/chart") setChartOpened(true);
  }, [location.pathname]);
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (location.pathname === "/more" && params.get("panel") === "trading") {
      params.delete("panel");
      navigate({ pathname: "/trading", search: params.toString() }, { replace: true });
    } else if (location.pathname !== "/data" && !tradingVisible && !pages.some((page) => page.path === location.pathname))
      navigate("/", { replace: true });
  }, [location.pathname, location.search, navigate, tradingVisible]);
  const returnToMore = useCallback(() => {
    if (location.state?.fromMore) navigate(-1);
    else navigate("/more", { replace: true });
  }, [location.state, navigate]);
  useEffect(() => {
    const back = (event: Event) => {
      // On Window, target listeners may run in registration order even when
      // the sheet listener uses capture. Let the open top layer own this event.
      if (event.defaultPrevented || document.querySelector(MOBILE_OVERLAYS))
        return;
      event.preventDefault();
      if (password) {
        if (!busy && !checking) setLoginIntent("discard");
        return;
      }
      void (async () => {
        if (location.pathname === "/chart" && (await chart.current?.back()))
          return;
        if (eventId) { await returnFromEvent(); return; }
        if (location.pathname === "/chart" && new URLSearchParams(location.search).get("from") === "briefing") { await flush(); navigate(-1); return; }
        await flush();
        if (location.pathname === "/data") returnToMore();
        else if (location.pathname !== "/") navigate("/");
        else shell.exit();
      })().catch((error) => report(String(error)));
    };
    addEventListener("mw-mobile-back", back);
    return () => removeEventListener("mw-mobile-back", back);
  }, [
    location.pathname,
    returnToMore,
    eventId,
    password,
    busy,
    checking,
    flush,
    shell,
    report,
    navigate,
  ]);
  useEffect(() => {
    if (!eventId) {
      setEventTarget(undefined); setEventError("");
      if (eventActive.current) { eventActive.current=false; const prior=eventReturn.current; eventReturn.current=undefined; if(prior){if(prior.symbol)setSymbol(prior.symbol);setChartTarget(prior.target)}else setChartTarget(undefined); if (prior?.path === location.pathname+location.search) prior.restore(); else dispatchEvent(new Event("mw-event-chart-abandon")); }
      return;
    }
    eventActive.current=true;
    if (!profile || !verified || state !== "online" || eventTarget?.eventId === eventId) return;
    const abort=new AbortController(); setEventTarget(undefined); setEventError("");
    const signal=AbortSignal.any([abort.signal,AbortSignal.timeout(10000)]);
    async function resolveTarget(id:string){
      if(!id.startsWith("trade-"))return alertChartTarget(await api<AlertEvent>(`/chart-alerts/events/${encodeURIComponent(id)}`,undefined,signal),Date.now());
      const ref=location.state?.replay;
      if(!ref?.account_id||"trade-"+ref.id!==id)throw Error("复盘引用已失效，请从历史重新打开");
      const params=new URLSearchParams({account_id:ref.account_id,id:ref.id});
      if(ref.source)params.set("replay_source",ref.source);
      if(ref.zone)params.set("replay_zone",ref.zone);
      const trade=await api<ArchivedTrade>("/trading/archive/detail?"+params,undefined,signal);
      const result=tradeTarget(trade);
      if(trade.account_id!==ref.account_id||result?.eventId!==id)throw Error("无法核对原订单，请返回历史");
      return result;
    }
    void resolveTarget(eventId).then(target=>{
      if(abort.signal.aborted)return;
      setEventTarget(target);setChartTarget(target);setSymbol(target.symbol);
    }).catch(error=>{if(!abort.signal.aborted)setEventError(errorMessage(error));});
    return ()=>abort.abort();
  },[eventId,profile?.subject,verified,state,eventRetry]);
  async function returnFromEvent() {
    if(chart.current && !(await chart.current.canLeave()))return;
    await flush();
    if(eventReturn.current)navigate(-1);
    else if(eventId?.startsWith("trade-"))navigate("/trading?tab=events",{replace:true});
    else navigate("/alerts?signal="+encodeURIComponent(eventId || eventTarget?.eventId || ""),{replace:true});
  }
  const openEventChart = (event: AlertEvent, restore: () => void) => {
    try {
      const target=alertChartTarget(event,Date.now());
      eventReturn.current={symbol,target:chartTarget,path:location.pathname+location.search,restore};eventActive.current=true;
      setEventTarget(target);setChartTarget(target);setSymbol(target.symbol);setEventError("");
      navigate("/chart?event="+encodeURIComponent(event.id));
    }catch(error){restore();report(errorMessage(error));}
  };
  function tradeTarget(t:ArchivedTrade) {
    const c=t.chart;
    if(!c?.symbol||!c.open_ms||!c.close_ms||!t.open_price||!t.close_price)return;
    const hours=(c.close_ms-c.open_ms)/3600000;
    const target:AlertChartTarget={compositeRevision:c.symbol.startsWith("MWC:")?c.revision_id:undefined,eventId:"trade-"+t.id,token:Date.now(),symbol:c.symbol,
      resolution:hours<2?"1":hours<16?"15":hours<120?"60":hours<720?"240":"1D",
      anchorMs:c.open_ms,occurredAtMs:c.open_ms,anchorKind:"intrabar-time",price:t.open_price,threshold:"",
      observed:"",unit:"价格",leftKind:"price",summary:[t.symbol,t.side,t.lots].filter(Boolean).join(" · "),
      trade:{endMs:c.close_ms,exit:t.close_price,sl:t.sl,source:c.source||"",symbolName:t.symbol}};
    return target;
  }
  function openTradeChart(t:ArchivedTrade) {
    const target=tradeTarget(t);
    if(!target)return;
    eventReturn.current={symbol,target:chartTarget,path:location.pathname+location.search,restore:()=>{}};eventActive.current=true;
    setEventTarget(target);setChartTarget(target);setSymbol(target.symbol);setEventError("");
    navigate("/chart?event="+encodeURIComponent(target.eventId),{state:{replay:{id:t.id,account_id:t.account_id,...t.replay}}});
  }
  async function logout() {
    if (signingOut.current) return;
    signingOut.current = true;
    verifiedSubject.current = undefined;
    const token = ++generation.current;
    session.current?.abort();
    notices.runtime.pause();
    setRecords(false);
    setProfile(undefined);
    setPassword("");
    setLoginError(undefined);
    setLoginIntent(undefined);
    setChecking(false);
    setSymbol("");
    setChartOpened(false);
    setState("login");
    setBusy(true);
    sessionAllowed.current = false;
    await clearOrigin(window.location.origin).catch(() =>
      report("本机缓存清理失败，请在系统设置清除此站点数据"),
    );
    // Keep CSRF until the request is constructed, even when local contents are removed first.
    try {
      await api("/logout", {}, AbortSignal.timeout(10000));
      report("已退出；服务器告警继续运行");
    } catch {
      report("本机内容已清除，服务端会话撤销未确认；服务器告警继续运行");
    }
    signingOut.current = false;
    if (token !== generation.current) return;
    setBusy(false);
    setCsrf("");
    shell.clearCookies();
    navigate("/", { replace: true });
  }
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || checking) return;
    setBusy(true);
    setLoginError(undefined);
    const token = ++generation.current,
      controller = new AbortController();
    session.current?.abort();
    session.current = controller;
    try {
      const result = await api("/login", { password }, controller.signal);
      if (token !== generation.current || controller.signal.aborted) return;
      setCsrf(result.csrf);
      setPassword("");
      sessionAllowed.current = true;
      await allowSession(
        window.location.origin,
        profileFor(window.location.origin, result.subject),
      ).catch(() => report("本机登录状态未记住"));
      if (token !== generation.current || controller.signal.aborted) return;
      setBusy(false);
      await refresh();
    } catch (error) {
      if (token === generation.current && !controller.signal.aborted) {
        setLoginError({
          password: error instanceof ApiError && error.status === 401,
          message:
            error instanceof ApiError && error.status === 401
              ? "密码不正确，请重新输入。"
              : error instanceof TypeError
                ? "请检查网络和服务器地址，输入的密码已保留。"
                : errorMessage(error),
        });
      }
    } finally {
      if (token === generation.current && !controller.signal.aborted)
        setBusy(false);
    }
  }
  async function select(row: Series, timeframe?: string) {
    if (!profile || !row.ticker) return;
    await flush();
    const resolution = timeframe && ({ M1: "1", M5: "5", M15: "15", M30: "30", H1: "60", H4: "240", D1: "1D", W1: "1W", MN: "1M" } as Record<string, string>)[timeframe];
    setChartTarget(resolution ? { symbol: row.ticker, resolution, token: Date.now() } : undefined);
    setSymbol(row.ticker);
    navigate("/chart");
    await writeSnapshot(profile, "chart-selection", row.ticker).catch(() =>
      report("本次品种选择未记住"),
    );
  }
  return (
    <CandleProvider light={theme==="light"} report={report}>
    <DisplayPreferences.Provider value={display}>
    <EventChartNavigation.Provider value={{suspended:Boolean(eventId) || Boolean(eventActive.current && eventReturn.current?.path !== location.pathname+location.search),open:openEventChart}}>
    <div
      className="mobile-app"
      data-theme={theme}
      data-page={location.pathname === "/" ? "watch" : undefined}
    >
      <a className="sr-only" href="#mobile-main">
        跳至主要内容
      </a>
      <main id="mobile-main">
        {state === "login" || !profile ? (
          <LoginPage
            password={password}
            changePassword={(value) => {
              setPassword(value);
              setLoginError(undefined);
            }}
            busy={busy}
            checking={checking || state === "loading"}
            error={loginError || (shell.error ? {message:shell.error} : undefined)}
            intent={loginIntent}
            setIntent={setLoginIntent}
            submit={login}
            reconnect={() => {
              setLoginError(undefined);
              void refresh();
            }}
            configure={async () => {
              await logout();
                        if (window.MWMobileHost) shell.configure();
            }}
          />
        ) : !display.ready ? <div className="mobile-settings-loading" aria-busy="true" aria-label="读取显示设置" /> : (
          <>
            {profile &&
              verified &&
              connection &&
              symbol &&
              (chartOpened || location.pathname === "/chart") && (
                <ChartHost engine={engine} session={tradingSession} online={state==="online"}
                  ref={chart}
                  profile={profile}
                  connection={connection}
                  preparation={preparation}
                  symbol={symbol}
                  target={chartTarget}
                  eventTarget={eventTarget}
                  returnFromBriefing={new URLSearchParams(location.search).get("from") === "briefing" ? () => {void (async()=>{if(chart.current && !(await chart.current.canLeave()))return;await flush();navigate(-1);})().catch(e=>report(errorMessage(e)));} : undefined}
                  returnFromEvent={() => void returnFromEvent().catch(error => report(errorMessage(error)))}
                  theme={theme}
                  rememberSymbol={(ticker) => {
                    setSymbol(ticker);
                    void writeSnapshot(
                      profile,
                      "chart-selection",
                      ticker,
                    ).catch(() => report("本次品种选择未记住"));
                  }}
                  visible={location.pathname === "/chart"}
                  report={scopedReports["图表"]}
                />
              )}
            {eventId && !eventTarget && <div className="chart-event-entry" role="status"><p>{eventError || (state === "online" ? "正在读取触发记录…" : "联网后可查看触发位置")}</p><Button variant="outline" onClick={() => void returnFromEvent()}>{eventId.startsWith("trade-")?"返回历史":"返回触发记录"}</Button>{eventError && <Button onClick={() => setEventRetry(x=>x+1)}>重试</Button>}</div>}
            {location.pathname === "/chart" && state !== "online" && !verified && (
              <ChartEmpty
                offline
                title="等待连接图表"
                action={
                  <Button disabled={checking} onClick={() => void refresh()}>
                    {checking ? "正在连接…" : "重新连接"}
                  </Button>
                }
              >
                上次图表设置已保留，连接核验后加载专业图表。
              </ChartEmpty>
            )}
            {location.pathname === "/chart" &&
              state === "online" &&
              !symbol && (
                <ChartEmpty
                  title="选择要查看的品种"
                  action={
                    <>
                      <Button onClick={() => navigate("/")}>前往自选</Button>
                      <Button variant="ghost" onClick={() => navigate("/data")}>
                        查看自建行情
                        <ChevronRight data-icon="inline-end" aria-hidden="true" />
                      </Button>
                    </>
                  }
                >
                  从自选或自建行情中选择。
                </ChartEmpty>
              )}
            {profile && (backgroundReady || !tradingVisible) && (
              <WatchPage
                reconnect={refresh}
                createAlert={ticker=>{setCreateAlert({ticker});navigate("/alerts")}}
                firstSymbol={setFirstWatchSymbol}
                profile={profile}
                online={state === "online"}
                connection={connection}
                visible={location.pathname === "/"}
                report={scopedReports["自选"]}
                open={(ticker) =>
                  void select({ ticker }).catch((error) =>
                    report(String(error)),
                  )
                }
              />
            )}
            {profile && (backgroundReady || !tradingVisible) && (
              <DataPage
                returnToMore={returnToMore}
                profile={profile}
                online={state === "online"}
                visible={location.pathname === "/data"}
                report={scopedReports["数据"]}
                open={(ticker) =>
                  void select({ ticker }).catch((error) =>
                    report(String(error)),
                  )
                }
              />
            )}
            {profile && (backgroundReady || !tradingVisible) && (
              <AlertsPage
                key={profile.origin + profile.subject}
                profile={profile}
                connection={connection}
                online={state === "online"}
                visible={location.pathname === "/alerts"}
                symbol={symbol}
                openChart={(ticker, frame) => void select({ ticker }, frame).catch(error => report(String(error)))}
                createToken={createAlert}
                runtime={notices.runtime}
                records={records}
                showRecords={() => setRecords(true)}
                closeRecords={() => setRecords(false)}
                report={scopedReports["告警"]}
              />
            )}
            {profile && (tradingVisible || eventTarget?.trade) && (<div hidden={!tradingVisible} style={{display:tradingVisible?"contents":"none"}}>
              <TradingPage key={JSON.stringify([profile.origin, profile.subject, profile.generation])}
                session={tradingSession} openChart={openTradeChart} online={state === "online" && verified && tradingVisible} target={new URLSearchParams(location.search)} /></div>
            )}
            {profile && (backgroundReady || !tradingVisible) && (
              <MorePage chartEngine={engine}
                key={JSON.stringify([profile.origin, profile.subject, profile.generation])}
                recordsOpen={records}
                tradingSession={tradingSession}
                profile={profile}
                visible={location.pathname === "/more"}
                openChart={ticker=>void select({ticker},"D1").then(()=>navigate("/chart?from=briefing",{replace:true})).catch(error=>report(errorMessage(error)))}
                online={state === "online"}
                theme={theme}
                connection={connection}
                shell={shell}
                records={() => setRecords(true)}
                logout={logout}
                report={scopedReports["更多"]}
                setTheme={() => {
                  const value = theme === "dark" ? "light" : "dark";
                  setTheme(value);
                  if (profile)
                    void writeSnapshot(profile, "theme", value).catch(() =>
                      report("主题未记住"),
                    );
                }}
              />
            )}
          </>
        )}
      </main>
      {profile && state !== "login" && (
        <nav ref={navigation} className="mobile-nav" aria-label="主导航">
          {pages.map(({ path, label, Icon }) => (
            <Link
              key={path}
              to={path}
              className={(location.pathname === "/data" ? "/more" : location.pathname) === path ? "active" : undefined}
              aria-current={location.pathname === path ? "page" : location.pathname === "/data" && path === "/more" ? "location" : undefined}
              onClick={(event) => {
                if (location.pathname !== "/chart" || path === "/chart") {
                  if (path !== location.pathname) setRecords(false);
                  return;
                }
                event.preventDefault();
                void (async () => {
                  if (!chart.current || (await chart.current.canLeave())) {
                    await flush();
                    setRecords(false);
                    navigate(path);
                  }
                })().catch((error) => report(String(error)));
              }}
            >
              <span className="mobile-nav-icon">
                <Icon aria-hidden="true" />
                {location.pathname === "/" &&
                  path === "/alerts" &&
                  Boolean(notices.state.alertUnread) && (
                    <small
                      className="mobile-watch-nav-count"
                      aria-label={`${notices.state.alertUnread} 条未处理告警`}
                    >
                      {notices.state.alertUnread}
                    </small>
                  )}
              </span>
              <span>
                {label}
                {location.pathname !== "/" &&
                  path === "/alerts" &&
                  Boolean(notices.state.alertUnread) && (
                    <small aria-label="未处理告警">
                      {" "}
                      · {notices.state.alertUnread}
                    </small>
                  )}
              </span>
            </Link>
          ))}
        </nav>
      )}
    </div>
    </EventChartNavigation.Provider>
    </DisplayPreferences.Provider>
    </CandleProvider>
  );
}
