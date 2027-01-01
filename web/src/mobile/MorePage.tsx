import CandleSettings from "./CandleSettings";
import {styles,usePalette} from "./candlePalette";
import {ChartNoAxesCombined,Check,CandlestickChart} from "lucide-react";
import { useContext } from "react";
import { DisplayPreferences } from "./displayPreferences";
import DisplayTimezoneSheet from "./DisplayTimezoneSheet";
import { displayTime, displayOffset } from "./displayTime";
import BriefingsSheet from "./BriefingsSheet";
import SessionHealthPanel, { useSessionHealth } from "./SessionHealthPanel";
import type { Profile } from "./cache";
import NotificationSettings from "./NotificationSettings";
import MoreShortcuts from "./MoreShortcuts";
import { useLocation } from "react-router-dom";
import LogsSheet from "./LogsSheet";
import { setLogVersions, setServerBuilds } from "./logs";
import { WEB_BUILD, buildLabel, parseBuild, parseHealth, type BuildInfo, type HealthResponse } from "./health";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Bell,
  ChevronDown,
  ChevronRight,
  Info,
  LogOut,
  Moon,
  Wifi,
  ArrowDownToLine,
  ScrollText,
  Globe2,
} from "lucide-react";
import { api, errorMessage } from "../api";
import type { MobileMarket } from "./market";
import type { MarketTransportState } from "../advanced/providerSubscriptions";
import PagePullRefresh from "./PagePullRefresh";
import MobileSheet from "./MobileSheet";
import { MobileOverlaysProvider, MobileConfirm, MobileFullPage } from "./WatchOverlays";
import { Switch } from "./components/ui/switch";
import { Button } from "./components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "./components/ui/collapsible";
import type { useMobileShell } from "./shell";
import type { TradingSession } from "./trading/trading";

type Panel = "timezone" | "legacyBriefing" | "connection" | "about" | "update";
const titles: Record<Panel, string> = {
  timezone: "显示时区",
  legacyBriefing: "历史简报",
  connection: "行情连接",
  about: "关于守望",
  update: "检查更新",
};

function versionLabel(build: BuildInfo) {
  if (build.source_tag || !build.source_sha) return buildLabel(build);
  return `开发版 · ${build.source_sha.slice(0, 8)}${build.dirty ? "（已修改）" : ""}`;
}

function MoreTime({ value }: { value: unknown }) {
  if (typeof value !== "number" || !value) return <>尚无记录</>;
  return <time className="more-time" dateTime={new Date(value).toISOString()}>{displayTime(value)}</time>;
}

function Setting({
  icon,
  label,
  value,
  state,
  onClick,
}: {
  icon: ReactNode;
  label: string;
  value?: string;
  state?: "positive" | "warning" | "neutral";
  onClick(): void;
}) {
  return (
    <Button
      variant="ghost"
      className="mobile-setting-row"
      aria-haspopup="dialog"
      onClick={onClick}
    >
      <span className="more-setting-icon" aria-hidden="true">
        {icon}
      </span>
      <span className="more-setting-label">{label}</span>
      {value && (state
        ? <small className="more-value-state" data-state={state}>{value}</small>
        : <small>{value}</small>)}
      <ChevronRight data-icon="inline-end" aria-hidden="true" />
    </Button>
  );
}

export default function MorePage({
  chartEngine,
  online,
  profile,
  visible = true,
  openChart,
  theme,
  setTheme,
  connection,
  shell,
  records,
  recordsOpen,
  logout,
  report,
  tradingSession,
}: {
  online: boolean;
  chartEngine?: ReturnType<typeof import("./ChartHost").useEngine>;
  profile?: Profile;
  visible?: boolean;
  openChart?(ticker:string):void;
  theme: string;
  setTheme(): void;
  connection?: MobileMarket;
  shell: ReturnType<typeof useMobileShell>;
  records(): void;
  recordsOpen: boolean;
  logout(): Promise<void>;
  report(message: string): void;
  tradingSession: TradingSession;
}) {
  const surface = useRef<HTMLElement>(null);
  const [pulling, setPulling] = useState(false);
  const display = useContext(DisplayPreferences);
  const [briefingTarget,setBriefingTarget]=useState<string>();
  const [confirmLogout, setConfirmLogout] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const logsFromConnection = useRef(false);
  const [notificationDirty, setNotificationDirty] = useState(false);
  const [notificationBusy, setNotificationBusy] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [logsScope, setLogsScope] = useState<"local" | "trading">("local");
  const [connectionError, setConnectionError] = useState("");
  const [updateError, setUpdateError] = useState("");

  const [health, setHealth] = useState<HealthResponse>();
  const [transport, setTransport] = useState<MarketTransportState>();
  const [readAt, setReadAt] = useState<number>();
  const [refreshing, setRefreshing] = useState(false);
  const [candidate, setCandidate] = useState<BuildInfo>();
  const healthRequest = useRef<AbortController | undefined>(undefined);
  const healthProfile = useRef(profile);
  healthProfile.current = profile;
  const location = useLocation();
  const [engineOpen,showEngine]=useState(false);
  const [engineError,engineFail]=useState("");
  const [colorsOpen,showColors]=useState(false);
  const {settings}=usePalette();
  const [panel, setPanel] = useState<Panel>();
  useEffect(() => {
    if (!visible) return;
    const requested = new URLSearchParams(location.search).get("panel");
    if (requested === "notifications") setNotificationsOpen(true);
    if (new URLSearchParams(location.search).get("logs") === "trading") {setLogsScope("trading"); setLogsOpen(true);}
  }, [location.key, visible]);
  useEffect(()=>{const value=new URLSearchParams(location.search).get("briefing");if(location.pathname==="/more" && value && /^[a-f0-9-]{36}$/.test(value)){setBriefingTarget(value);setPanel("legacyBriefing");}},[location.key]);
  const sessions = useSessionHealth(visible && panel === "connection", online, profile);
  const [switchServer, setSwitchServer] = useState(false);
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    if (visible) return;
    logsFromConnection.current = false;
    showColors(false);
    setLogsOpen(false);
    setNotificationsOpen(false);
    setPanel(undefined);
  }, [visible]);
  useEffect(() => visible ? connection?.observe(setTransport) : undefined, [connection, visible]);
  async function refresh() {
    if (!online) {
      report("连接核验后可读取服务状态");
      return;
    }
    if (refreshing) return;
    const target = profile;
    const identity = (value?: Profile) => JSON.stringify([value?.origin, value?.subject, value?.schema, value?.generation || 0]);
    const controller = new AbortController();
    healthRequest.current?.abort();
    healthRequest.current = controller;
    setRefreshing(true);
    setConnectionError("");
    try {
      const result = await api<unknown>("/health", undefined, controller.signal);
      if (controller.signal.aborted || identity(healthProfile.current) !== identity(target)) return;
      const checked = Date.now();
      setHealth(parseHealth(result));
      setServerBuilds(result, checked, target);
      setReadAt(checked);
    } catch (error) {
      if (controller.signal.aborted) return;
      setConnectionError(errorMessage(error));
      report(errorMessage(error));
    } finally {
      if (healthRequest.current === controller) setRefreshing(false);
    }
  }
  useEffect(() => {
    setHealth(undefined);
    setReadAt(undefined);
  }, [profile?.origin, profile?.subject, profile?.generation]);
  useEffect(() => {
    if (online && visible) void refresh();
    return () => { healthRequest.current?.abort(); setRefreshing(false); };
  }, [online, visible, profile?.origin, profile?.subject, profile?.generation]);
  useEffect(() => {
    setLogVersions(buildLabel(WEB_BUILD), shell.info?.appVersion);
  }, [shell.info?.appVersion]);
  useEffect(() => {
    if (panel !== "update" || !visible || !online) return;
    setCandidate(undefined);
    const controller = new AbortController();
    void fetch("/m/shell-manifest.json", { signal: controller.signal })
      .then((response) => response.json())
      .then((value) => {
        if (!controller.signal.aborted) {
          setCandidate(parseBuild(value.build));
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [panel, visible, online]);
  const transportState = online ? (transport?.state ?? "connecting") : "offline";
  const connectionLabel = {
    offline: "离线", idle: "暂无订阅", connecting: "连接中", open: "已连接", error: "重连中",
  }[transportState];
  const connectionHelp = {
    idle: "当前暂无行情订阅，打开自选或图表后会按需连接。",
    offline: "联网后会自动核验会话并恢复行情订阅。",
    connecting: "正在连接行情服务，连接后将自动接收报价。",
    error: "正在重连行情服务，可在运行日志查看最近的变化。",
    open: "手机正在接收行情。MT4 账户连接请在交易页查看。",
  }[transportState];
  const connectionTone = transportState === "open" ? "positive" : transportState === "error" ? "warning" : "neutral";
  const updateBusy = shell.appUpdate?.status === "checking" || shell.appUpdate?.status === "downloading";
  const notificationState =
    !online || connectionError || health?.ntfy_configured == null ? "待核验"
    : !health.ntfy_configured ? "未配置"
    : health.delivery_enabled == null ? "待核验"
    : health.delivery_enabled ? "已启用" : "已关闭";
  const zoneLabel = displayOffset();
  const openLogs = () => {
    setLogsScope("local");
    setLogsOpen(true);
  };
  return (
    <section
      ref={surface}
      className="mobile-content mobile-more mobile-controls"
      hidden={!visible}
      aria-label="更多设置"
    >
      <MobileOverlaysProvider>
        <header className="more-title">
          <h1>更多</h1>
          <Button variant="plain" className="more-timezone" aria-label={`显示时区 ${zoneLabel}`}
            aria-haspopup="dialog" onClick={() => setPanel("timezone")}>
            <Globe2 aria-hidden="true" />{zoneLabel}<ChevronDown aria-hidden="true" />
          </Button>
        </header>
        <PagePullRefresh surface={surface}
          enabled={visible && online && !engineOpen && !colorsOpen && !panel && !notificationsOpen && !logsOpen && !confirmLogout && !switchServer}
          refreshing={pulling} refresh={() => { if (!refreshing) {setPulling(true); void refresh().finally(() => setPulling(false));} }} />
        <MoreShortcuts openLogs={openLogs} />
        <section className="mobile-setting-group" aria-labelledby="more-services">
          <h2 id="more-services">连接与通知</h2>
          <div>
            <Setting icon={<Wifi />} label="行情连接" value={connectionLabel} state={connectionTone} onClick={() => setPanel("connection")} />
            <Setting icon={<Bell />} label="后台通知" value={notificationState}
              state={notificationState === "已启用" ? "positive" : "neutral"} onClick={() => setNotificationsOpen(true)} />
          </div>
        </section>
        <section className="mobile-setting-group" aria-labelledby="more-app">
          <h2 id="more-app">应用设置</h2>
          <div>
            {chartEngine && <Setting icon={<ChartNoAxesCombined/>} label="图表类型" value={chartEngine.name==="light"?"轻量图表":"专业图表"} onClick={()=>{engineFail("");showEngine(true)}}/>}
            <Setting icon={<CandlestickChart/>} label="K 线配色" value={styles[settings.id]} onClick={()=>showColors(true)}/>
            <label className="mobile-setting-row">
              <span className="more-setting-icon" aria-hidden="true"><Moon /></span>
              <span className="more-setting-label">深色模式</span>
              <Switch size="lg" checked={theme === "dark"} onCheckedChange={setTheme} />
            </label>
            <Setting icon={<ArrowDownToLine />} label="检查更新"
              value={updateBusy ? (shell.appUpdate?.status === "downloading" ? "下载中" : "检查中") : shell.update ? "有网页更新" : undefined}
              onClick={() => { setUpdateError(""); setPanel("update"); }} />
            <Setting icon={<CandlestickChart/>} label="历史复盘" value="交易工具" onClick={()=>window.location.assign("/m/practice")} />
            {health?.oms_development_simulation && <Setting icon={<CandlestickChart/>} label="闭市模拟" value="开发工具" onClick={()=>window.location.assign("/m/simulation")} />}
            <Setting icon={<Info />} label="关于守望" onClick={() => setPanel("about")} />
          </div>
        </section>
        <Button variant="ghost" className="more-logout" disabled={leaving} onClick={() => setConfirmLogout(true)}>
          <LogOut aria-hidden="true" />{leaving ? "正在退出…" : "退出登录"}
        </Button>
        {confirmLogout && <MobileConfirm title="退出登录？" description="退出当前账户并清除本机内容，服务器告警继续运行。"
          actionLabel="退出登录" destructive onClose={() => setConfirmLogout(false)}
          onAccept={() => {
            setConfirmLogout(false);
            setLeaving(true);
            void logout().catch(error => { setLeaving(false); report(errorMessage(error)); });
          }} />}
        <MobileFullPage title="后台通知" open={visible && notificationsOpen}
          dirty={notificationDirty} dismissible={!notificationBusy} close={() => setNotificationsOpen(false)}
          suspended={notificationsOpen && recordsOpen}>
          <NotificationSettings online={online} profile={profile}
            state={(dirty, busy) => { setNotificationDirty(dirty); setNotificationBusy(busy); }}
            changed={() => void refresh()}
            records={records} />
        </MobileFullPage>
        <LogsSheet
          open={logsOpen && visible}
          suspended={logsOpen && recordsOpen}
          online={online}
          initialScope={logsScope}
          tradingSession={tradingSession}
          close={() => setLogsOpen(false)}
          records={records}
          onClosed={() => {
            if (logsFromConnection.current) {
              logsFromConnection.current = false;
              setPanel("connection");
            }
          }}
        />
        {chartEngine&&<MobileSheet open={visible&&engineOpen} title="图表类型" close={()=>showEngine(false)}>
          <div className="more-panel">
            {(["professional","light"] as const).map(id=><Button key={id} variant="ghost" className="mobile-setting-row" aria-pressed={chartEngine.name===id} onClick={()=>void chartEngine.select(id).then(()=>showEngine(false)).catch(()=>engineFail("设置未保存，请重试"))}>
              {id==="light"?<ChartNoAxesCombined/>:<CandlestickChart/>}<span className="more-setting-label">{id==="light"?"轻量图表":"专业图表"}</span>{chartEngine.name===id&&<Check/>}
            </Button>)}
            <p>两种图表共用 K 线配色，画线和指标布局分别保存在本机。</p>
            {engineError&&<p role="alert">{engineError}</p>}
          </div>
        </MobileSheet>}
        <CandleSettings open={visible && colorsOpen} close={()=>showColors(false)} toggleTheme={setTheme} />
        <MobileSheet
          open={Boolean(panel) && visible}
          dismissible={!display.saving}
          title={panel ? titles[panel] : "设置"}
          close={() => setPanel(undefined)}
          onClosed={() => { if (logsFromConnection.current) openLogs(); }}
        >
          {panel === "legacyBriefing" && profile && <BriefingsSheet profile={profile} online={online && visible} target={briefingTarget} legacyOnly closeLegacy={() => setPanel(undefined)} openChart={ticker=>openChart?.(ticker)} />}
          {panel === "update" && (
            <div className="more-panel">
              <dl className="mobile-facts more-facts">
                <div>
                  <dt>当前应用</dt>
                  <dd>{shell.info?.appVersion || "手机浏览器"}</dd>
                </div>
                <div>
                  <dt>网页构建</dt>
                  <dd className="more-version">{versionLabel(WEB_BUILD)}</dd>
                </div>
              </dl>
              {online && candidate?.source_sha && JSON.stringify(candidate) !== JSON.stringify(WEB_BUILD) && <p className="more-description">可用网页更新：{versionLabel(candidate)}</p>}
              <p className="more-description" role="status">
                {!online ? "联网后可以检查更新。" : shell.appUpdate?.label ||
                  "检查应用和网页更新，保留服务器设置与本机数据。"}
              </p>
              {(updateError || shell.error) && (
                <p className="mobile-inline-error" role="alert">
                  {updateError || shell.error}
                </p>
              )}
              <div className="mobile-sheet-actions more-panel-actions">
                <Button
                  disabled={!online || updateBusy}
                  onClick={() => {
                    setUpdateError("");
                    void shell.checkUpdates().catch((error) => {
                      setUpdateError(errorMessage(error));
                      report(errorMessage(error));
                    });
                  }}
                >
                  <ArrowDownToLine data-icon="inline-start" aria-hidden="true" />
                  {shell.appUpdate?.status === "checking"
                    ? "正在检查…"
                    : shell.appUpdate?.status === "downloading"
                      ? "正在下载…"
                      : "检查更新"}
                </Button>
                {online && shell.update && (
                  <Button
                    variant="outline"
                    onClick={() => {
                      setUpdateError("");
                      void shell.apply().catch((error) => {
                        setUpdateError(errorMessage(error));
                        report(errorMessage(error));
                      });
                    }}
                  >
                    应用网页更新
                  </Button>
                )}
              </div>
              {shell.appUpdate?.status === "unsupported" &&
                window.MWMobileHost && (
                  <p className="more-description">
                    请使用安装包覆盖安装，无需卸载。
                  </p>
                )}
            </div>
          )}
          {panel === "timezone" && <DisplayTimezoneSheet online={online} onApplied={() => setPanel(current => current === "timezone" ? undefined : current)} />}
          {panel === "connection" && (
            <div className="more-panel">
              {connectionError && (
                <p className="mobile-inline-error" role="alert">
                  {connectionError}
                </p>
              )}
              <dl className="mobile-facts more-facts">
                <div>
                  <dt className="more-market-title"><Wifi aria-hidden="true" />行情推送</dt>
                  <dd className="more-value-state" role="status" data-state={connectionTone}>{connectionLabel}</dd>
                </div>
                <div>
                  <dt>服务器</dt>
                  <dd>{window.location.origin}</dd>
                </div>
                <div>
                  <dt>会话</dt>
                  <dd>{online ? "已核验" : "连接尚未核验"}</dd>
                </div>
                <div>
                  <dt>最近心跳</dt>
                  <dd>
                    {online ? (
                      <MoreTime value={transport?.heartbeatAt} />
                    ) : (
                      "待确认"
                    )}
                  </dd>
                </div>
              </dl>
              <p className="more-description">
                {connectionHelp}
              </p>
              <div className="more-card">
                <SessionHealthPanel state={sessions} />
                <Button variant="ghost" className="more-open-logs" onClick={() => {
                  logsFromConnection.current = true;
                  setPanel(undefined);
                }}>
                  <ScrollText aria-hidden="true" />运行日志<ChevronRight aria-hidden="true" />
                </Button>
              </div>
              <div className="mobile-sheet-actions more-panel-actions">
                <Button
                  variant="outline"
                  disabled={!online || refreshing}
                  onClick={() => void refresh()}
                >
                  {refreshing ? "正在刷新…" : "刷新服务状态"}
                </Button>
                <Button variant="ghost" onClick={() => setSwitchServer(true)}>
                  切换服务器
                </Button>
              </div>
            </div>
          )}
          {panel === "about" && (
            <div className="more-panel">
              <dl className="mobile-facts more-facts">
                <div>
                  <dt>应用版本</dt>
                  <dd>{shell.info?.appVersion || "手机浏览器"}</dd>
                </div>
                <div>
                  <dt>网页构建</dt>
                  <dd className="more-version">{versionLabel(WEB_BUILD)}</dd>
                </div>
                <div>
                  <dt>服务器版本</dt>
                  <dd>{health ? versionLabel(health.build) : "未知"}</dd>
                </div>
              </dl>
              <p className="more-description">{!online || connectionError ? "上次核对" : "核对时间"}：<MoreTime value={readAt} /></p>
              {connectionError && <p className="mobile-inline-error" role="alert">{connectionError}</p>}
              <Collapsible className="more-environment more-card">
                <CollapsibleTrigger render={<Button variant="ghost" className="more-environment-trigger" />}>
                  后台版本<ChevronDown data-icon="inline-end" aria-hidden="true" />
                </CollapsibleTrigger>
                <CollapsibleContent>
                  <dl className="mobile-facts more-facts">
                    {health?.roles.map(role => <div className="more-fact-wide" key={role.role}>
                      <dt>{role.role}</dt><dd className="more-version">{buildLabel(role.build)} · {role.state === "stale" ? "心跳陈旧" : role.state === "missing" ? "无记录" : "最后记录"} · <MoreTime value={role.checked_at || role.started_at} /></dd>
                    </div>)}
                    {!health?.roles.length && <div><dt>后台</dt><dd>未知</dd></div>}
                  </dl>
                </CollapsibleContent>
              </Collapsible>
              <Collapsible className="more-environment more-card">
                <CollapsibleTrigger
                  render={
                    <Button
                      variant="ghost"
                      className="more-environment-trigger"
                    />
                  }
                >
                  运行环境
                  <ChevronDown data-icon="inline-end" aria-hidden="true" />
                </CollapsibleTrigger>
                <CollapsibleContent>
                  <dl className="mobile-facts more-facts">
                    <div className="more-fact-wide"><dt>网页源码</dt><dd className="more-version">{WEB_BUILD.source_sha || "未知"}</dd></div>
                    <div className="more-fact-wide"><dt>网页构建时间</dt><dd>{WEB_BUILD.built_at || "未知"}</dd></div>
                    <div className="more-fact-wide"><dt>API 源码</dt><dd className="more-version">{health?.build.source_sha || "未知"}</dd></div>
                    <div className="more-fact-wide"><dt>API 构建时间</dt><dd>{health?.build.built_at || "未知"}</dd></div>
                    <div>
                      <dt>客户端</dt>
                      <dd>{shell.info ? "Android" : "手机浏览器"}</dd>
                    </div>
                    <div className="more-fact-wide">
                      <dt>{shell.info ? "WebView" : "浏览器"}</dt>
                      <dd>
                        {shell.info?.webViewVersion || navigator.userAgent}
                      </dd>
                    </div>
                  </dl>
                </CollapsibleContent>
              </Collapsible>
            </div>
          )}
        </MobileSheet>
        {switchServer && (
          <MobileConfirm
            title="切换服务器？"
            description="将退出当前账户并清除本机内容，服务器告警继续运行。"
            actionLabel="切换服务器"
            destructive
            onClose={() => setSwitchServer(false)}
            onAccept={() => {
              setSwitchServer(false);
              void logout()
                .then(() => shell.configure())
                .catch((error) => {
                  setConnectionError(errorMessage(error));
                  report(errorMessage(error));
                });
            }}
          />
        )}
      </MobileOverlaysProvider>
    </section>
  );
}
