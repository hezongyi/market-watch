import { useContext } from "react";
import { DisplayPreferences } from "./displayPreferences";
import DisplayTimezoneSheet from "./DisplayTimezoneSheet";
import { displayTime, displayOffset } from "./displayTime";
import BriefingsSheet from "./BriefingsSheet";
import SessionHealthPanel, { useSessionHealth } from "./SessionHealthPanel";
import type { Profile } from "./cache";
import NotificationSettings from "./NotificationSettings";
import { Link, useLocation } from "react-router-dom";
import LogsSheet from "./LogsSheet";
import { setLogVersions, setServerBuilds } from "./logs";
import { WEB_BUILD, buildLabel, parseBuild, parseHealth, type BuildInfo, type HealthResponse } from "./health";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Bell,
  Database,
  ChevronDown,
  ChevronRight,
  History,
  Info,
  LogOut,
  Moon,
  Sun,
  Wifi,
  Download,
  ScrollText,
  Globe,
} from "lucide-react";
import { api, errorMessage } from "../api";
import type { MobileMarket } from "./market";
import type { MarketTransportState } from "../advanced/providerSubscriptions";
import PagePullRefresh from "./PagePullRefresh";
import MobileSheet from "./MobileSheet";
import { MobileOverlaysProvider, MobileConfirm } from "./WatchOverlays";
import { Button } from "./components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "./components/ui/collapsible";
import type { useMobileShell } from "./shell";
import type { TradingSession } from "./trading/trading";

type Panel = "timezone" | "legacyBriefing" | "connection" | "notifications" | "about" | "update";
const titles: Record<Panel, string> = {
  timezone: "显示时区",
  legacyBriefing: "历史简报",
  connection: "连接状态",
  notifications: "后台通知",
  about: "关于守望",
  update: "检查更新",
};

function MoreTime({ value }: { value: unknown }) {
  if (typeof value !== "number" || !value) return <>尚无记录</>;
  return <time className="more-time" dateTime={new Date(value).toISOString()}>{displayTime(value)}</time>;
}

function Setting({
  icon,
  label,
  value,
  state,
  toggle,
  onClick,
}: {
  icon: ReactNode;
  label: string;
  value?: string;
  state?: "positive" | "warning" | "neutral";
  toggle?: boolean;
  onClick(): void;
}) {
  return (
    <Button
      variant="ghost"
      className="mobile-setting-row"
      aria-pressed={toggle}
      aria-haspopup={toggle === undefined ? "dialog" : undefined}
      onClick={onClick}
    >
      <span className="more-setting-icon" aria-hidden="true">
        {icon}
      </span>
      <span className="more-setting-label">{label}</span>
      {value && (state
        ? <small className="more-value-state" data-state={state}>{value}</small>
        : <small>{value}</small>)}
      {toggle === undefined ? (
        <ChevronRight data-icon="inline-end" aria-hidden="true" />
      ) : (
        <span className="more-setting-tail" aria-hidden="true" />
      )}
    </Button>
  );
}

export default function MorePage({
  online,
  profile,
  visible = true,
  openChart,
  theme,
  setTheme,
  connection,
  shell,
  records,
  logout,
  report,
  tradingSession,
}: {
  online: boolean;
  profile?: Profile;
  visible?: boolean;
  openChart?(ticker:string):void;
  theme: string;
  setTheme(): void;
  connection?: MobileMarket;
  shell: ReturnType<typeof useMobileShell>;
  records(): void;
  logout(): Promise<void>;
  report(message: string): void;
  tradingSession: TradingSession;
}) {
  const surface = useRef<HTMLElement>(null);
  const [pulling, setPulling] = useState(false);
  const display = useContext(DisplayPreferences);
  const [briefingTarget,setBriefingTarget]=useState<string>();
  const [notificationDirty, setNotificationDirty] = useState(false);
  const [notificationBusy, setNotificationBusy] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [logsScope, setLogsScope] = useState<"local" | "trading">("local");
  const [connectionError, setConnectionError] = useState("");
  const [updateError, setUpdateError] = useState("");
  const pendingLogRecords = useRef(false);
  const [health, setHealth] = useState<HealthResponse>();
  const [transport, setTransport] = useState<MarketTransportState>();
  const [readAt, setReadAt] = useState<number>();
  const [refreshing, setRefreshing] = useState(false);
  const [candidate, setCandidate] = useState<BuildInfo>();
  const healthRequest = useRef<AbortController | undefined>(undefined);
  const healthProfile = useRef(profile);
  healthProfile.current = profile;
  const location = useLocation();
  const [panel, setPanel] = useState<Panel | undefined>(() => new URLSearchParams(location.search).get("panel") === "notifications" ? "notifications" : undefined);
  useEffect(() => {
    const requested = new URLSearchParams(location.search).get("panel");
    if (requested === "notifications") setPanel(requested);
    if (new URLSearchParams(location.search).get("logs") === "trading") {setLogsScope("trading"); setLogsOpen(true);}
  }, [location.key]);
  useEffect(()=>{const value=new URLSearchParams(location.search).get("briefing");if(location.pathname==="/more" && value && /^[a-f0-9-]{36}$/.test(value)){setBriefingTarget(value);setPanel("legacyBriefing");}},[location.key]);
  const sessions = useSessionHealth(visible && panel === "connection", online, profile);
  const [switchServer, setSwitchServer] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const pendingRecords = useRef(false);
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
  }, [panel]);
  const sse = !online
    ? "等待连接"
    : transport?.state === "open"
      ? "已连接"
      : transport?.state === "error"
        ? "正在重连"
        : "无活跃连接";
  const updateBusy =
    shell.appUpdate?.status === "checking" ||
    shell.appUpdate?.status === "downloading";
  const notificationState = !health
    ? "待核验"
    : !health.ntfy_configured
      ? "未配置"
      : health.delivery_enabled
        ? "已启用"
        : "未启用";
  const connectionTone = !online || transport?.state === "idle"
    ? "neutral"
    : transport?.state === "error"
      ? "warning"
      : transport?.state === "open"
        ? "positive"
        : "neutral";
  const notificationTone = !health
    ? "neutral"
    : !health.ntfy_configured || !health.delivery_enabled
      ? "warning"
      : "positive";
  return (
    <section
      ref={surface}
      className="mobile-content mobile-more mobile-controls"
      hidden={!visible}
      aria-label="更多设置"
    >
      <MobileOverlaysProvider>
        <header className="more-title">
          <div className="more-title-copy">
            <h1>更多</h1>
            <p>连接、通知与应用设置</p>
          </div>
        </header>
        <PagePullRefresh surface={surface} enabled={visible && online && !panel && !logsOpen && !switchServer}
          refreshing={pulling} refresh={() => { if (!refreshing) {setPulling(true); void refresh().finally(() => setPulling(false));} }} />
        <section className="more-shortcut-section" aria-labelledby="more-shortcuts-title">
          <h2 id="more-shortcuts-title">快捷入口</h2>
          <div className="more-shortcuts">
            <Link to="/data" state={{ fromMore: true }} className="more-shortcut" aria-label="数据管理，自建行情与来源">
              <span className="more-shortcut-top">
                <span className="more-shortcut-icon more-shortcut-data" aria-hidden="true"><Database /></span>
                <ChevronRight aria-hidden="true" />
              </span>
              <span className="more-shortcut-title">数据管理</span>
              <span className="more-shortcut-description">自建行情与来源</span>
            </Link>
            <Button type="button" variant="ghost" className="more-shortcut" onClick={records} aria-label="告警记录，触发与异常">
              <span className="more-shortcut-top">
                <span className="more-shortcut-icon more-shortcut-alerts" aria-hidden="true"><History /></span>
                <ChevronRight aria-hidden="true" />
              </span>
              <span className="more-shortcut-title">告警记录</span>
              <span className="more-shortcut-description">触发与异常</span>
            </Button>
          </div>
        </section>
        <section className="mobile-setting-group more-service-group" aria-labelledby="more-services">
          <h2 id="more-services">运行服务</h2>
          <div>
            <Setting icon={<Wifi />} label="行情连接" value={sse} state={connectionTone} onClick={() => setPanel("connection")} />
            <Setting icon={<Bell />} label="后台通知" value={notificationState} state={notificationTone} onClick={() => setPanel("notifications")} />
            <Setting icon={<ScrollText />} label="运行日志" value="本机与交易事件" onClick={() => {setLogsScope("local"); setLogsOpen(true);}} />
          </div>
        </section>
        <section className="mobile-setting-group" aria-labelledby="more-preferences">
          <h2 id="more-preferences">偏好设置</h2>
          <div>
            <Setting
              icon={theme === "dark" ? <Moon /> : <Sun />}
              label="显示主题"
              value={undefined}
              toggle={theme === "dark"}
              onClick={setTheme}
            />
            <Setting icon={<Globe />} label="显示时区" value={display.zone === "Asia/Shanghai" ? "UTC+8" : displayOffset()} onClick={() => setPanel("timezone")} />
          </div>
        </section>
        <section className="mobile-setting-group" aria-labelledby="more-app">
          <h2 id="more-app">应用</h2>
          <div>
            <Setting
              icon={<Download />}
              label="检查更新"
              value={
                shell.update
                  ? "有网页更新"
                  : updateBusy
                    ? shell.appUpdate?.status === "downloading"
                      ? "下载中"
                      : "检查中"
                    : shell.info?.appVersion || "网页与应用"
              }
              onClick={() => {
                setUpdateError("");
                setPanel("update");
              }}
            />
            <Setting
              icon={<Info />}
              label="关于守望"
              value="版本信息"
              onClick={() => setPanel("about")}
            />
          </div>
        </section>
        <Button
          variant="ghost"
          className="more-logout"
          disabled={leaving}
          onClick={() => {
            setLeaving(true);
            void logout().catch((error) => {
              setLeaving(false);
              report(errorMessage(error));
            });
          }}
        >
          <LogOut data-icon="inline-start" aria-hidden="true" />
          {leaving ? "正在退出…" : "退出登录"}
        </Button>
        <LogsSheet
          open={logsOpen}
          initialScope={logsScope}
          tradingSession={tradingSession}
          close={() => setLogsOpen(false)}
          records={() => {
            pendingLogRecords.current = true;
            setLogsOpen(false);
          }}
          onClosed={() => {
            if (pendingLogRecords.current) {
              pendingLogRecords.current = false;
              records();
            }
          }}
        />
        <MobileSheet
          open={Boolean(panel) && visible}
          dirty={panel === "notifications" && notificationDirty}
          dismissible={!notificationBusy && !display.saving}
          title={panel ? titles[panel] : "设置"}
          close={() => setPanel(undefined)}
          onClosed={() => {
            if (pendingRecords.current) {
              pendingRecords.current = false;
              records();
            }
          }}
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
                  <dd className="more-version">{buildLabel(WEB_BUILD)}</dd>
                </div>
              </dl>
              {candidate?.source_sha && JSON.stringify(candidate) !== JSON.stringify(WEB_BUILD) && <p className="more-description">可用网页更新：{buildLabel(candidate)}</p>}
              <p className="more-description" role="status">
                {shell.appUpdate?.label ||
                  "检查应用和网页更新，保留服务器设置与本机数据。"}
              </p>
              {(updateError || shell.error) && (
                <p className="mobile-inline-error" role="alert">
                  {updateError || shell.error}
                </p>
              )}
              <div className="mobile-sheet-actions more-panel-actions">
                <Button
                  disabled={updateBusy}
                  onClick={() => {
                    setUpdateError("");
                    void shell.checkUpdates().catch((error) => {
                      setUpdateError(errorMessage(error));
                      report(errorMessage(error));
                    });
                  }}
                >
                  <Download data-icon="inline-start" aria-hidden="true" />
                  {shell.appUpdate?.status === "checking"
                    ? "正在检查…"
                    : shell.appUpdate?.status === "downloading"
                      ? "正在下载…"
                      : "检查更新"}
                </Button>
                {shell.update && (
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
          {panel === "timezone" && <DisplayTimezoneSheet online={online} />}
          {panel === "connection" && (
            <div className="more-panel">
              <div className="more-connection-state" role="status">
                <span
                  data-connected={
                    (online && transport?.state === "open") || undefined
                  }
                  aria-hidden="true"
                />
                <strong>{sse}</strong>
                <small>行情连接</small>
              </div>
              {connectionError && (
                <p className="mobile-inline-error" role="alert">
                  {connectionError}
                </p>
              )}
              <dl className="mobile-facts more-facts">
                <div className="more-fact-wide">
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
              <SessionHealthPanel state={sessions} />
              <div className="mobile-sheet-actions more-panel-actions">
                <Button
                  variant="outline"
                  disabled={!online || refreshing}
                  onClick={() => void refresh()}
                >
                  {refreshing ? "正在刷新…" : "刷新服务状态"}
                </Button>
                <Button variant="ghost" onClick={() => setSwitchServer(true)}>
                  换服务器
                </Button>
              </div>
            </div>
          )}
          {panel === "notifications" && <NotificationSettings
            online={online}
            state={(dirty, busy) => { setNotificationDirty(dirty); setNotificationBusy(busy); }}
            changed={() => void refresh()}
            records={() => { pendingRecords.current = true; setPanel(undefined); }}
          />}
          {panel === "about" && (
            <div className="more-panel">
              <dl className="mobile-facts more-facts">
                <div>
                  <dt>App</dt>
                  <dd>{shell.info?.appVersion || "手机浏览器"}</dd>
                </div>
                <div>
                  <dt>网页构建</dt>
                  <dd className="more-version">{buildLabel(WEB_BUILD)}</dd>
                </div>
                <div>
                  <dt>服务器版本</dt>
                  <dd>{health ? buildLabel(health.build) : "未知"}</dd>
                </div>
              </dl>
              <p className="more-description">{!online || connectionError ? "上次核对" : "核对时间"}：<MoreTime value={readAt} /></p>
              {connectionError && <p className="mobile-inline-error" role="alert">{connectionError}</p>}
              <Collapsible className="more-environment">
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
              <Collapsible className="more-environment">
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
