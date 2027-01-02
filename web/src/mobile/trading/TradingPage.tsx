import PlanValidation from "./PlanValidation";
import {Ellipsis} from "lucide-react";
import { useTradingEnvironment } from "./environment";
import {SnapshotContext} from "./tradingSnapshots";
import {useWarmPlans} from "./warmPlans";
import {PlanDiagnostics} from "./WatchCard";
import {PlanHelpButton} from "./PlanStatusHelp";
import {verifyChartIntent,type ChartPreset} from "./chartDraft";
import {TicketChart} from "./OrderChart";
import { ruleContext } from "./PlanOverview";
import type {MonthlySelection} from "./MonthlyPnl";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { errorMessage } from "../../api";
import { readSnapshot, writeSnapshot } from "../cache";
import { Button } from "../components/ui/button";
import { RadioGroup, RadioGroupItem } from "../components/ui/radio-group";
import { Switch } from "../components/ui/switch";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../components/ui/tabs";
import { TabsPanels } from "../components/TabsPanels";
import MobileSheet from "../MobileSheet";
import { MobileOverlaysProvider } from "../WatchOverlays";
import { ChevronDown, CircleCheck, Layers, Plus, ListFilter, LayoutGrid, X, LayoutTemplate } from "lucide-react";
import PagePullRefresh from "../PagePullRefresh";
import OrderPnlSheet from "./OrderPnlSheet";
import ArchivePnlSheet from "./ArchivePnlSheet";
import { displayTime } from "../displayTime";
import LinkedOrderSheet,{ShowLinkedOrder} from "./LinkedOrderSheet";
import type {LinkedOrder, PlanHistory} from "./PlanHistoryPanel";
import { usePnlOrders } from "./usePnlOrders";
import {type ArchivedTrade} from "./ArchivePanel";
import TradingHistoryPanel from "./TradingHistoryPanel";
import ArchiveFilters, {historyDefaults, historyFiltered, type HistoryFilters} from "./ArchiveFilters";
import TradingPlanList from "./TradingPlanList";
import { HeaderIconButton } from "../components/HeaderIconButton";
import TradingOverview from "./TradingOverview";
import TradingOrderSheet from "./TradingOrderSheet";
import PlanEntryPage from "./PlanEntryPage";
import DirectOpenPage from "./DirectOpenPage";
import { EntryGroup, EntryRow } from "./EntryRows";
import HoldingHandoff from "./HoldingHandoff";
import OrderManagement from "./OrderManagement";
import "./order-detail.css";
import TradingPlanSheet from "./TradingPlanSheet";
import PlanFullPage from "./PlanFullPage";
import { planCacheKey, planPath, readPlanRoute, usePlanRead, type PlanPage } from "./planRoute";
import { ARCHIVE_ALL_ID, accountPreference, accountMode, actions, clearTradingReadFailure, logTradingReadFailure, plansForTicket, type Account, type Intent, type Order, type Plan, type TradingSession } from "./trading";
import { orderHeading, TradingOrderFacts, TradingOrderList } from "./TradingOrderList";
import { planPresentation } from "./planPresentation";
import { advanceConnectionSample, displayConnection, useConnectionClock, type ConnectionSample } from "./accountConnection";
import { AccountIdentity, executionEnabled } from "./AccountIdentity";

const planPageTitles: Partial<Record<PlanPage, string>> = {
  timeline: "过程记录", positions: "管理持仓", versions: "交易思路与版本",
  rules: "全部计划规则", rule: "规则详情", event: "执行依据", edit: "调整计划", review: "审阅修改",
  join: "加入持仓", transfer: "转交管理", manage: "计划管理", release: "解除托管",
};

async function loadPlanPages(trading: typeof import("./trading").trading,account: Account, signal: AbortSignal): Promise<Account> {
  if (!account.page) return account;
  const plans = new Map(account.plans.filter(plan => plan.state !== "archived").map(plan => [plan.id, plan]));
  let nextOffset = account.page.next_plan_offset;
  while (nextOffset != null) {
    const page = await trading.planPage(account.id, nextOffset, signal);
    for (const plan of page.plans) if (plan.state !== "archived") plans.set(plan.id, plan);
    const followingOffset = page.page?.next_plan_offset;
    nextOffset = followingOffset != null && followingOffset > nextOffset ? followingOffset : null;
  }
  return { ...account, plans: [...plans.values()], page: { ...account.page, next_plan_offset: nextOffset } };
}

function mergePlanPages(current: Account, cachedPlans: Plan[]): Account {
  if (!current.page) return current;
  const plans = new Map(cachedPlans.filter(plan => plan.state !== "archived").map(plan => [plan.id, plan]));
  for (const plan of current.plans) if (plan.state !== "archived") plans.set(plan.id, plan);
  return { ...current, plans: [...plans.values()], page: { ...current.page, next_plan_offset: null } };
}

export default function TradingPage({ online, target, session, openChart, practice }: { practice?:{tab?:string;select:(tab:string)=>void;chart:(open:(preset:ChartPreset)=>void)=>React.ReactNode;result:React.ReactNode;block:(blocked:boolean)=>void}; online: boolean; target: URLSearchParams; session: TradingSession; openChart(t:ArchivedTrade):void }) {
  const { trading, now: businessNow, virtual, revision, readBars } = useTradingEnvironment();
  const navigate = useNavigate();
  const [linked,setLinked]=useState<LinkedOrder>();
  const [loadedPool,setLoadedPool]=useState(false);
  const [verifiedOrderAccount, setVerifiedOrderAccount] = useState<string>();
  const location = useLocation();
  const [intent] = useState(()=>location.state?.draftToken && session.chartIntent?.token===location.state.draftToken ? session.chartIntent : undefined);
  useEffect(()=>{if(intent && session.chartIntent===intent)session.chartIntent=undefined},[intent,session]);
  const pendingIntent=useRef(intent);
  const [intentError,rejectIntent]=useState("");
  const chartVisible = location.pathname === "/chart";
  const route = readPlanRoute(location.pathname);
  const routeAccount = route?.accountId;
  const needsPlanOrders = !!route && ["join", "transfer", "edit", "review"].includes(route.page);
  const allowPlanNavigation = useRef(false);
  const planScroll = useRef(new Map<string, number>());
  const replayRecords = useRef(new Map<string, PlanHistory>());
  const expandedHoldings = useRef(new Map<string, boolean>());
  const listScroll = useRef<number | undefined>(undefined);
  const surface = useRef<HTMLDivElement>(null);
  const pageEnd=useRef<HTMLDivElement>(null);
  const planPagesCache = useRef<{ accountId: string; refresh: number; plans: Plan[] } | undefined>(undefined);
  const historyReturnScroll = useRef<number | undefined>(undefined);
  const [pulling, setPulling] = useState(false);
  const [verifiedRead, setVerifiedRead] = useState(false);
  const [connectionSamples, setConnectionSamples] = useState<Record<string, ConnectionSample>>({});
  const realClock = useConnectionClock(connectionSamples, online && !virtual);
  const connectionClock = virtual ? businessNow() : realClock;
  const [accounts, setAccounts] = useState<Account[]>(session.accounts), [accountId, setAccountId] = useState(intent?.accountId??session.selected);
  const preferredAccount = useRef(intent?.accountId || session.preferred || session.selected);
  const [monthlySelection, setMonthlySelection] = useState<MonthlySelection>();
  const [historyPlans,setHistoryPlans] = useState(false);
  const [historyFilters, setHistoryFilters] = useState<HistoryFilters>(historyDefaults);
  const [archivePnlOpen, setArchivePnlOpen] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false), [filterOpening, setFilterOpening] = useState(0);
  const [refresh, setRefresh] = useState(0), [readAt, setReadAt] = useState(session.readAt);
  const [tab, setTab] = useState(practice?.tab??(target.get("tab")==="events"?"events":target.get("tab")==="plans"?"plans":"overview"));
  const [morePlans,showMorePlans]=useState(false);
  const [createMenu, setCreateMenu] = useState(false);
  const pendingCreate = useRef<"new" | "holding" | "template" | undefined>(undefined);
  const [planEditor, setPlanEditor] = useState<{ accountId: string; templateStart: boolean; preset?:ChartPreset; draft?: Plan }>();
  const planListScroll = useRef<number | undefined>(undefined);
  const createPlanButton = useRef<HTMLButtonElement>(null);
  const pendingLocation = useRef<{ tab: string; group: string } | undefined>(undefined);
  const pendingLogs = useRef(false);
  const [sheet, setSheet] = useState<{kind:"handoff";manualOnly?:boolean;join?:boolean;ticket?:string;source?:Plan;draft?:Plan} | { kind: "order"; manage?: boolean; order?: Order; action: Intent["action"] } | { kind: "detail"; order: Order }>();
  const [directAccountId, setDirectAccountId] = useState("");
  const [sheetOpen, setSheetOpen] = useState(false), [dirty, setDirty] = useState(false), [busy, setBusy] = useState(false);
  const archivedAccounts = accounts.filter(a => a.identity.environment === "archived");
  const archiveAggregate: Account | undefined = archivedAccounts.length ? {
    ...archivedAccounts[0], id: ARCHIVE_ALL_ID, archive_account_ids: archivedAccounts.map(a => a.id),
    display_login: `${archivedAccounts.length} 个账户`, archive_first_year: undefined,
    identity: {...archivedAccounts[0].identity, broker: "全部归档账户", login: String(archivedAccounts.length), server: "全部"},
    enabled: false, blockers: [], plans: [], observed_at: null,
    snapshot: {...archivedAccounts[0].snapshot, equity: undefined, balance: undefined, free_margin: undefined,
      orders: [], history: [], complete: true, captured_at: undefined},
  } : undefined;
  const visibleAccountId = routeAccount ?? accountId;
  const account = visibleAccountId === ARCHIVE_ALL_ID ? archiveAggregate : accounts.find(a => a.id === visibleAccountId);
  const [pnlOpen, setPnlOpen] = useState(false), [orderSymbol, setOrderSymbol] = useState("");
  const pnl = usePnlOrders(account, online && !directAccountId && (sheetOpen || !!planEditor || (route ? needsPlanOrders : tab === "orders")),session.snapshots);
  const archived=account?.identity.environment==="archived";
  const [accountsOpen, setAccountsOpen] = useState(false);
  const [archiveAccountsExpanded, setArchiveAccountsExpanded] = useState(false);
  const [switchRequest, setSwitchRequest] = useState<{ accountId: string; enabled: boolean; key: string }>();
  const [switchBusy, setSwitchBusy] = useState(false), [switchError, setSwitchError] = useState("");
  const switchAccount = accounts.find(a => a.id === switchRequest?.accountId);
  const orderedAccounts = [
    ...accounts.filter(a => a.identity.environment === "live"),
    ...accounts.filter(a => a.identity.environment === "demo"),
    ...(archiveAggregate ? [archiveAggregate] : []),
    ...(archiveAccountsExpanded ? [...archivedAccounts].sort((left, right) =>
      (right.archive_first_year ?? 0) - (left.archive_first_year ?? 0)) : []),
  ];
  useEffect(() => {
    if (intent || session.accounts.length || !session.profile) return;
    let active = true;
    void session.restoreAccounts(()=>active).then(restored => {
      if (!active || !restored) return;
      preferredAccount.current = session.preferred || session.selected;
      activeAccount.current = session.selected;
      setAccounts(session.accounts);
      setAccountId(session.selected);
      setReadAt(session.readAt);
    }).catch(() => {});
    return () => { active = false; };
  }, [session]);
  function closeAccounts() {
    setAccountsOpen(false);
    setSwitchRequest(undefined);
    setSwitchError("");
  }
  const sheetAccountId = useRef("");
  const activeAccount = useRef("");
  activeAccount.current = accountId;
  function selectAccount(id: string, freshSnapshot = false) {
    if (!freshSnapshot) preferredAccount.current = id;
    if (id !== activeAccount.current && !freshSnapshot) {
      setVerifiedRead(false);
      setRefresh(value => value + 1);
    }
    setLinked(undefined);
    activeAccount.current = id; session.selected = id;
    setAccountId(id); setPnlOpen(false); setArchivePnlOpen(false); setOrderSymbol(""); setSheetOpen(false); setSheet(undefined); closeAccounts();
    setDirectAccountId("");
    setPlanEditor(undefined); planListScroll.current = undefined;
    setMonthlySelection(undefined); setHistoryPlans(false); setHistoryFilters(historyDefaults()); setFiltersOpen(false); if(!freshSnapshot)setTab("overview");
  }
  useEffect(() => { if (surface.current) surface.current.scrollTop = 0; }, [accountId, tab]);
  useLayoutEffect(() => {
    if (planEditor || planListScroll.current == null || !surface.current) return;
    surface.current.scrollTop = planListScroll.current;
    planListScroll.current = undefined;
    if (!sheetOpen) createPlanButton.current?.focus({ preventScroll: true });
  }, [planEditor, sheetOpen]);
  useEffect(() => {
    const pending = pendingLocation.current;
    if (!pending || pending.tab !== tab) return;
    const frame = requestAnimationFrame(() => {
      const target = surface.current?.querySelector<HTMLElement>(`[data-trading-group="${pending.group}"]`);
      if (target && surface.current) {
        surface.current.scrollTop += target.getBoundingClientRect().top - surface.current.getBoundingClientRect().top - 12;
        pendingLocation.current = undefined;
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [tab, account?.plans.length, account?.snapshot.orders.length]);
  function locate(tabId: string, group: string) { pendingLocation.current = { tab: tabId, group }; setTab(tabId); }
  function openTradingLogs() {
    if (sheetOpen) { pendingLogs.current = true; setSheetOpen(false); }
    else navigate("/more?logs=trading");
  }
  useEffect(() => {
    if (!online || tab !== "events" || historyReturnScroll.current == null) return;
    // The chart hides this page, so its carousel can briefly measure zero.
    // Restore after the visible page and its panel have both been measured.
    const top = historyReturnScroll.current;
    let second = 0;
    const first = requestAnimationFrame(() => {second = requestAnimationFrame(() => {
      if (surface.current) surface.current.scrollTop = top;
      historyReturnScroll.current = undefined;
    });});
    return () => {cancelAnimationFrame(first); cancelAnimationFrame(second);};
  }, [online, tab]);
  const targetAccount = target.get("account"), targetPlan = target.get("plan"), targetCommand = target.get("command");
  useEffect(() => {
    if (chartVisible || routeAccount) return;
    if (targetAccount && targetPlan && !busy && !dirty && !planEditor && !sheetOpen) {
      const query = targetCommand ? new URLSearchParams({command: targetCommand}) : undefined;
      navigate(planPath(targetAccount, targetPlan, targetCommand ? "event" : "main", query), {replace: true});
    } else if (targetAccount && accounts.some(item => item.id === targetAccount)) {
      if (activeAccount.current !== targetAccount) selectAccount(targetAccount);
      setTab("plans");
    }
  }, [chartVisible, routeAccount, targetAccount, targetPlan, targetCommand, busy, dirty, planEditor, sheetOpen, accounts.length, navigate]);
  const changed = () => { session.snapshots.invalidate(); setRefresh(r => r + 1); };
  const detail = usePlanRead(session, route, online, refresh);
  // List rows lack broker reconciliation. Never mount a detail layout from them while reading.
  const plan = detail.plan;
  const waitingForDetail = online && !detail.problem && (!plan || session.planSummaries.has(plan));
  const ruleHeader = route?.page === "rule" && plan ? ruleContext(plan,new URLSearchParams(location.search)) : undefined;
  const allowedToView = !verifiedRead || !!account;
  useLayoutEffect(() => {
    if (routeAccount || listScroll.current == null || !surface.current) return;
    surface.current.scrollTop = listScroll.current;
    listScroll.current = undefined;
  }, [routeAccount]);
  useEffect(() => {
    if (!online || chartVisible || directAccountId) { setPulling(false); return; }
    let stopped = false, timer: ReturnType<typeof setTimeout>, activeController: AbortController | undefined;
    const pollInterval = 12_000;
    let nextDelay = pollInterval;
    let failures = 0;
    let statusTimer: ReturnType<typeof setTimeout>, statusController: AbortController | undefined;
    function stopStatus() {
      clearTimeout(statusTimer);
      statusController?.abort();
      statusController = undefined;
    }
    function sampleStatus(items: Account[]) {
      const sampledAt = businessNow();
      setConnectionSamples(previous => Object.fromEntries(items
        .filter(item => item.identity.environment !== "archived")
        .map(item => [item.id, advanceConnectionSample(previous[item.id], item.snapshot, sampledAt, item.observed_at)])));
    }
    // Keep the two-snapshot connection check independent of slow order/plan reads.
    function scheduleStatus() {
      if (stopped || document.hidden) return;
      statusTimer = setTimeout(async () => {
        if (stopped || document.hidden) return;
        const controller = new AbortController();
        statusController = controller;
        const timeout = setTimeout(() => controller.abort(), 5000);
        try {
          const { items } = await trading.summary(controller.signal);
          if (!stopped && !controller.signal.aborted) sampleStatus(items);
        } catch (error) {
          if (!stopped && !controller.signal.aborted && [401, 403].includes((error as {status?: number}).status ?? 0)) {
            setConnectionSamples({});
            setRefresh(value => value + 1);
            return;
          }
          // The connection clock expires old samples during transient failures.
        } finally {
          clearTimeout(timeout);
          if (statusController === controller) scheduleStatus();
        }
      }, 3000);
    }
    function schedule() {
      clearTimeout(timer);
      if (!stopped && !document.hidden) timer = setTimeout(() => void load(), nextDelay);
    }
    async function load() {
      if (stopped || document.hidden || activeController) return;
      const controller = new AbortController();
      const started = businessNow();
      activeController = controller;
      stopStatus();
      try {
        let legacy = false;
        const result = await trading.summary(controller.signal).catch(e => {
          if (e.status !== 404) throw e;
          legacy = true;
          return trading.accounts(controller.signal);
        });
        if (stopped || controller.signal.aborted) return;
        sampleStatus(result.items);
        if (!legacy) scheduleStatus();
        const preference = !stopped && !preferredAccount.current && result.items.length && session.profile
          ? await readSnapshot<string>(session.profile, accountPreference).catch(() => undefined)
          : undefined;
        if (preference?.value) preferredAccount.current = preference.value;
        if (stopped || controller.signal.aborted) return;
        const activeIsAggregate = activeAccount.current === ARCHIVE_ALL_ID && result.items.some(a => a.identity.environment === "archived");
        const preferred = preferredAccount.current === ARCHIVE_ALL_ID && result.items.some(a=>a.identity.environment==="archived")
          ? ARCHIVE_ALL_ID : result.items.find(a => a.id === preferredAccount.current)?.id;
        if (!routeAccount && !activeIsAggregate && preferred && preferred !== activeAccount.current) {
          selectAccount(preferred, true);
        } else if (!routeAccount && !activeIsAggregate && !result.items.some(a => a.id === activeAccount.current)) {
          const fallback = result.items.find(a => a.identity.environment === "demo") ?? result.items[0];
          selectAccount(fallback?.id ?? "", true);
        }
        if (!legacy && tab !== "plans") setAccounts(current => result.items.map(summary => {
          const prior = current.find(a => a.id === summary.id);
          return prior ? { ...prior, ...summary, plans: prior.plans,
            snapshot: { ...prior.snapshot, ...summary.snapshot, orders: prior.snapshot.orders } } : summary;
        }));
        const id = routeAccount ?? activeAccount.current;
        let detail = result.items.find(a => a.id === id);
        if (!legacy && id && id !== ARCHIVE_ALL_ID && (!routeAccount || sheetOpen || needsPlanOrders)) {
          detail = tab === "events" && !sheetOpen && !needsPlanOrders ? await trading.overview(id, controller.signal)
            : await trading.state(id, "plan_offset", 0, controller.signal);
        }
        if (detail?.page?.counts && tab==="plans" && !routeAccount) {
          const prior=session.accounts.find(a=>a.id===id);
          // Revalidate already visible pages without retaining deleted or archived rows.
          if(prior && prior.page?.snapshot===detail.page.snapshot) {
            if(detail.page.group_cursors){
              for(const group of Object.keys(detail.page.group_cursors)){
                const count=(plans:Plan[])=>plans.filter(p=>p.workflow?.group===group).length;
                while(detail.page.group_cursors[group] && count(detail.plans)<count(prior.plans)){
                  const more=await trading.workflowPage(id,detail.page.group_cursors[group]!,controller.signal,group);
                  detail.plans.push(...more.plans);
                  detail.page.group_cursors[group]=more.page.cursor;
                }
              }
            }else while(detail.page.cursor && detail.plans.length<prior.plans.length) {
              const more=await trading.workflowPage(id,detail.page.cursor,controller.signal);
              detail.plans.push(...more.plans);
              detail.page.cursor=more.page.cursor;
            }
          }
        } else if (detail && tab === "plans" && !legacy && !routeAccount) {
          const cached = planPagesCache.current;
          if (cached?.accountId === id && cached.refresh === refresh) {
            detail = mergePlanPages(detail, cached.plans);
          } else {
            detail = await loadPlanPages(trading,detail, controller.signal);
            if (detail.page?.next_plan_offset == null) {
              planPagesCache.current = { accountId: id, refresh, plans: detail.plans };
            }
          }
        }
        if (detail) {
          if (stopped || controller.signal.aborted || id !== (routeAccount ?? activeAccount.current) || detail.id !== id) return;
          if (legacy || (tab !== "events" || sheetOpen || needsPlanOrders) && (!routeAccount || sheetOpen || needsPlanOrders))
            setVerifiedOrderAccount(detail.id);
          result.items = result.items.map(a => a.id === id ? { ...a, ...detail } : a);
        }
        if (routeAccount && !legacy && !sheetOpen && !needsPlanOrders) {
          // Account summaries carry freshness, but omit lists and order data.
          result.items = result.items.map(summary => {
            const prior = session.accounts.find(item => item.id === summary.id);
            return prior ? {...prior, ...summary, plans: prior.plans,
              snapshot: {...prior.snapshot, ...summary.snapshot, orders: prior.snapshot.orders}} : summary;
          });
        }
        const draft=pendingIntent.current;
        if(draft && !routeAccount){
          try{
            if(!detail || detail.id!==draft.accountId)throw Error("所选账户已不可用");
            const preset=await verifyChartIntent(detail,draft,controller.signal,readBars);
            if(stopped||controller.signal.aborted||activeAccount.current!==detail.id)return;
            pendingIntent.current=undefined;
            setPlanEditor({accountId:detail.id,templateStart:false,preset});
          }catch(error){
            if(stopped||controller.signal.aborted)return;
            pendingIntent.current=undefined;
            rejectIntent(error instanceof Error?error.message:"无法核对图表，请重新选择");return;
          }
        }
        result.items.forEach(a => session.rememberEquity(a));
        session.rememberAccounts(result.items); session.readAt = businessNow();
        setAccounts(result.items); setReadAt(session.readAt); setVerifiedRead(true);
        // Leave time for the next state read before the 15s verification deadline.
        // Cap at eight plan reads/minute even when the broker snapshot is old.
        failures = 0;
        nextDelay = pollInterval;
        if (tab === "plans" && detail?.watch_v1 && !routeAccount && !sheetOpen) {
          const now = businessNow();
          const age = now - (detail.snapshot.captured_at ?? 0);
          if (age >= 0 && age < 15_000)
            nextDelay = Math.max(7500 - (now - started), 4000, 10_000 - age);
        }
        clearTradingReadFailure("account snapshot");
      } catch (e) {
        if (stopped || controller.signal.aborted) return;
        if ([401, 403].includes((e as {status?: number}).status ?? 0)) {
          stopStatus();
          setConnectionSamples({});
          session.denyAccounts(); session.events.clear(); session.planDetails.clear();
          setAccounts([]); setVerifiedOrderAccount(undefined); setVerifiedRead(false); setSheetOpen(false);
        }
        if(pendingIntent.current){pendingIntent.current=undefined;rejectIntent("账户读取失败，请返回图表重新选择")}
        if (tab === "plans") nextDelay = Math.min(60_000, pollInterval * 2 ** Math.min(failures++, 3));
        logTradingReadFailure("account snapshot", e);
      }
      finally {
        if (activeController === controller) {
          activeController = undefined;
          if (!stopped) { setPulling(false); schedule(); }
        }
      }
    }
    function visibilityChanged() {
      clearTimeout(timer);
      if (document.hidden) { stopStatus(); activeController?.abort(); activeController = undefined; }
      else void load();
    }
    document.addEventListener("visibilitychange", visibilityChanged);
    void load();
    return () => {
      stopped = true; clearTimeout(timer); stopStatus(); activeController?.abort();
      document.removeEventListener("visibilitychange", visibilityChanged);
    };
  }, [revision, online, refresh, chartVisible, session, tab, accountId, accountsOpen, sheetOpen, directAccountId, routeAccount, needsPlanOrders]);
  useEffect(() => { if (!sheetOpen) { setDirty(false); setBusy(false); } }, [sheetOpen]);
  const [freshnessCheckAt, setFreshnessCheckAt] = useState(businessNow());
  const freshnessAt = account?.identity.environment === "archived" ? undefined : Math.min(
    account?.observed_at ?? 0,
    account?.snapshot.captured_at ?? 0,
  );
  useEffect(() => {
    setFreshnessCheckAt(businessNow());
    if (!freshnessAt) return;
    const timer = setTimeout(() => setFreshnessCheckAt(businessNow()), Math.max(0, freshnessAt + 15_001 - businessNow()));
    return () => clearTimeout(timer);
  }, [revision,freshnessAt]);
  const stale = !archived && (!online || !verifiedRead || !freshnessAt || freshnessCheckAt > freshnessAt + 15_000);
  useEffect(()=>{
    const groups=account?.page?.group_cursors;
    const cursor=account?.page?.cursor, node=pageEnd.current;
    if(!node || !cursor || !account || !online || tab!=="plans" || routeAccount) return;
    const controller=new AbortController();
    const observer=new IntersectionObserver(entries=>{
      const target=entries.find(e=>e.isIntersecting)?.target;
      if(!target)return;
      const group=target.getAttribute("data-plan-page") || undefined;
      const mark=group?groups?.[group]:cursor;
      if(!mark)return;
      observer.disconnect();
      trading.workflowPage(account.id,mark,controller.signal,group).then(more=>{
        if(controller.signal.aborted)return;
        const append=(prior:Account[])=>prior.map(a=>a.id===account.id && a.page?.cursor===cursor &&
          (!group || a.page.group_cursors?.[group]===mark)
          ? {...a, plans:[...a.plans,...more.plans],page:{...a.page,...(group?
            {group_cursors:{...a.page.group_cursors,[group]:more.page.cursor}}:{cursor:more.page.cursor})}}:a);
        session.accounts=append(session.accounts);
        setAccounts(append);
      }).catch(error=>{
        if(!controller.signal.aborted){
          logTradingReadFailure("plan pagination",error);
          if(error.status===409)setRefresh(v=>v+1);
        }
      });
    },{root:surface.current,rootMargin:"250px"});
    if(groups)surface.current?.querySelectorAll("[data-plan-page]").forEach(el=>observer.observe(el));
    else observer.observe(node);
    return ()=>{observer.disconnect();controller.abort();};
  },[account,online,tab,routeAccount]);
  const enabled = !!account && executionEnabled(account);
  const disabled = !enabled || !!account?.blockers.length;
  const connectionFor = (item: Account) => displayConnection(connectionSamples[item.id], online, connectionClock);
  const connection = account && connectionFor(account);
  const protectionAttentionPlanIds = new Set(Object.keys(account?.snapshot.protection_conflicts || {})
    .flatMap(ticket => plansForTicket(account?.plans || [], ticket).map(plan => plan.id)));
  function openFilters() {setFilterOpening(value => value + 1); setFiltersOpen(true);}
  function open(value: NonNullable<typeof sheet>) { setLoadedPool(false); sheetAccountId.current = account?.id || ""; setSheet(value); setSheetOpen(true); }
  function pushPlan(id: string, page: PlanPage = "main", query?: URLSearchParams, summary?: Plan, replace = false, replay?: PlanHistory, fromList = false) {
    if (busy || dirty) return;
    if (!account) return;
    if (route?.page === "manage" && route.planId === id) replace = true;
    if (!route) listScroll.current = surface.current?.scrollTop ?? listScroll.current;
    if (summary) {
      const key = planCacheKey(account.id, id);
      const previous = session.planDetails.get(key);
      const partial = fromList && account.watch_v1;
      if (!previous || summary.version > previous.version ||
          (summary.version === previous.version && (!partial || session.planSummaries.has(previous)))) {
        if (partial) session.planSummaries.add(summary);
        session.planDetails.set(key, summary);
      }
    }
    setDirty(false); setBusy(false); setLoadedPool(false);
    const replayKey = replay && crypto.randomUUID();
    if (replay && replayKey) replayRecords.current.set(replayKey, replay);
    allowPlanNavigation.current = true;
    navigate(planPath(account.id, id, page, query), {replace, state: {planParent: replace ? location.state?.planParent : true, replayKey}});
  }
  function openPlanHistory(id: string, replay?: PlanHistory) {
    setSheetOpen(false);
    pushPlan(id, "main", undefined, account?.plans.find(item => item.id === id), false, replay, true);
  }
  function backFromPlan() {
    if (!route) return;
    setBusy(false); setDirty(false);
    allowPlanNavigation.current = true;
    if (location.state?.planParent) { navigate(-1); return; }
    if (route.page !== "main") navigate(planPath(route.accountId, route.planId), {replace: true});
    else navigate("/trading?" + new URLSearchParams({account: route.accountId}), {replace: true});
  }
  useLayoutEffect(() => {
    allowPlanNavigation.current = false;
    setBusy(false);
    setDirty(false);
  }, [location.key]);
  const detailOrder = sheet?.kind === "detail" ? sheet.order : undefined;
  const historical = detailOrder?.status === "closed" || detailOrder?.status === "cancelled";
  const loadingOrders=account?.page?.next_order_offset!=null && (!pnl.complete||pnl.outdated);
  const awaitingSnapshot = online && account && !archived && verifiedOrderAccount !== account.id;
  const needsOrderRead = !!account && (verifiedOrderAccount !== account.id || loadingOrders);
  useEffect(()=>{
    if((sheet?.kind==="handoff"||planEditor||needsPlanOrders)&&!needsOrderRead)setLoadedPool(true);
  },[sheet?.kind,planEditor,needsOrderRead,needsPlanOrders]);
  const orderSnapshot = pnl.complete && !pnl.outdated ? pnl.snapshot : account?.snapshot;
  const verifiedOrders = orderSnapshot?.orders ?? [];
  const cached=stale||account?.blockers.some(b=>b==="SNAPSHOT_STALE"||b==="BRIDGE_OFFLINE");
  const currentOrder = !historical && detailOrder ? verifiedOrders.find(o =>
    o.ticket === detailOrder.ticket && o.status === detailOrder.status && o.symbol===detailOrder.symbol &&
    o.order_type===detailOrder.order_type && (!detailOrder.broker_time || (o.open_time??o.broker_time)===(detailOrder.open_time??detailOrder.broker_time))) : undefined;
  const ticket = currentOrder ?? detailOrder;
  const ticketStep = account?.snapshot.instruments?.find(i=>i.symbol===ticket?.symbol)?.lot_step;
  const verifiedTicket = !!currentOrder && !cached && !!orderSnapshot?.complete && orderSnapshot.ea_online && orderSnapshot.broker_online;
  const managerId = currentOrder?.position?.manager_plan_id;
  let sheetTitle = "审阅交易计划";
  if (sheet?.kind === "handoff") sheetTitle = sheet.draft ? "审阅交接" : sheet.manualOnly ? "托管已有持仓" : verifiedOrders.some(o=>o.ticket===sheet.ticket && o.position?.manager_plan_id) ? "转交管理" : "管理持仓";
  if (ticket) sheetTitle = historical ? "历史订单详情" : orderHeading(ticket,ticketStep);
  if (sheet?.kind === "order") sheetTitle = sheet.manage ? "持仓托管" : sheet.action === "open" ? "新建交易计划" : actions[sheet.action];
  useEffect(()=>practice?.select(tab),[tab,practice?.select]);
  useEffect(()=>practice?.block(!!route||!!planEditor||sheetOpen||dirty||busy||createMenu),[practice?.block,!!route,!!planEditor,sheetOpen,dirty,busy,createMenu]);
  const canDraft = !!account && !archived && online;
  const canReadCurrent = canDraft && !stale;

  useWarmPlans(session,account,!virtual && online && !stale && !route && tab==="plans" && !sheetOpen && !planEditor && !directAccountId);
  if(intentError||pendingIntent.current&&!planEditor)return <div className="mobile-controls mobile-trading"><p role="status">{intentError||"核对账户和图表行情…"}</p><Button variant="outline" onClick={()=>navigate(-1)}>返回图表</Button></div>;
  if (account && !archived && account.id === directAccountId) return <DirectOpenPage key={account.id}
    account={account} initialConnection={connectionSamples[account.id]} profileKey={JSON.stringify([session.profile?.origin, session.profile?.subject])} online={online} changed={changed}
    close={() => { setDirectAccountId(""); changed(); }}
    viewOrder={order => { setDirectAccountId(""); open({kind:"detail",order}); changed(); }} />;

  if (account && !archived && planEditor?.accountId === account.id) return <SnapshotContext.Provider value={{store:session.snapshots,account:account.id}}><div className="mobile-controls plan-entry-surface">
    <MobileOverlaysProvider>
    <PlanEntryPage session={session} key={account.id} account={account} identity={<AccountIdentity account={account} compact />}
      preset={planEditor.preset} templateStart={planEditor.templateStart} initialDraft={planEditor.draft} online={canDraft} changed={changed}
      close={() => { setPlanEditor(undefined); if(planEditor.preset && !practice)navigate(-1); }}
      openSaved={plan => { if ((routeAccount ?? activeAccount.current) === account.id) { setPlanEditor(undefined); pushPlan(plan.id, "main", undefined, plan, !!route); } }}
      renderManagement={(composer, stateChanged) => (!loadingOrders || loadedPool) ?
        <HoldingHandoff account={{...account,snapshot:orderSnapshot ?? account.snapshot}} orders={verifiedOrders} start={{}} composer={composer}
          disabled={disabled || !online || stale || loadingOrders} stateChanged={stateChanged}
          done={plan => { if ((routeAccount ?? activeAccount.current) === account.id) {
            changed(); setPlanEditor(undefined); pushPlan(plan.id, "main", undefined, plan, !!route);
          } }} />
        : <div className="mobile-trading"><p role="status">{pnl.error || "正在核对其余持仓…"}</p>
          <Button variant="plain" onClick={() => composer.back(composer)}>返回新建计划</Button></div>} />
    </MobileOverlaysProvider>
  </div></SnapshotContext.Provider>;

  return <SnapshotContext.Provider value={{store:session.snapshots,account:account?.id??""}}><section className="mobile-content mobile-controls mobile-trading trading-page" aria-label="交易">
    <MobileOverlaysProvider suspended={chartVisible || !!linked}>
    <ShowLinkedOrder.Provider value={setLinked}>
    <div className={route ? "trading-list-hidden" : "trading-list-surface"} inert={!!route}>
    <header className="mobile-title">
      <Button variant="plain" className="mobile-group-button trading-account-trigger"
        aria-label={account ? `选择交易账户，当前为${accountMode(account)} ${account.identity.currency}，${account.identity.broker} ${account.display_login ?? account.identity.login}${archived ? "" : `，${connection?.label}，交易许可已${enabled ? "开启" : "关闭"}`}` : "选择交易账户"}
        aria-haspopup="dialog" aria-expanded={accountsOpen} disabled={!account || virtual} onClick={() => setAccountsOpen(true)}>
        {account ? <AccountIdentity account={account} connection={connection} permission={virtual?undefined:enabled} picker={!virtual} /> : "交易账户"}
      </Button>
      <div className="mobile-header-actions">
        {tab==="plans" && <PlanHelpButton key={account?.id} account={account}/> }
        {tab==="plans"&&account&&!virtual&&!archived&&<HeaderIconButton icon={Ellipsis} label="更多计划操作" aria-haspopup="dialog" aria-expanded={morePlans} onClick={()=>showMorePlans(true)}/> }
        {tab === "events" ? <>
          <HeaderIconButton icon={ListFilter} label="筛选历史记录" aria-haspopup="dialog" aria-expanded={filtersOpen}
            active={!!monthlySelection || historyFiltered(historyFilters)} onClick={openFilters} />
          {!monthlySelection&&<HeaderIconButton icon={LayoutGrid} label="查看历史盈亏分布" aria-haspopup="dialog" aria-expanded={archivePnlOpen}
            active={!!historyFilters.symbol} onClick={()=>setArchivePnlOpen(true)} />}
        </> : tab === "orders" && !virtual && !archived ? <HeaderIconButton icon={Plus} label="市价开仓"
          disabled={!account} onClick={() => setDirectAccountId(account?.id ?? "")} /> : tab === "plans" && !archived && <HeaderIconButton ref={createPlanButton} icon={Plus} label="新建交易计划" aria-haspopup="dialog" aria-expanded={createMenu}
          disabled={!canDraft} onClick={() => setCreateMenu(true)} />}
      </div>
    </header>
      <Tabs swipe value={tab} onValueChange={v => setTab(String(v))}>
        {account && <div className="mobile-page-tabs-nav"><TabsList variant="line" aria-label="交易视图">{[["overview", practice?"图表":"概览"], ["plans", "计划"], ["orders", "订单"], ["events", practice?"结果":"历史"]].map(([value, label]) => <TabsTrigger value={value} key={value}>{label}</TabsTrigger>)}</TabsList></div>}
        <div className="trading-panel-scroll" ref={surface}>
    <PagePullRefresh surface={surface} enabled={online && !route && !sheetOpen && !accountsOpen && !filtersOpen && !pnlOpen && !busy}
      scope={accountId + tab} refreshing={pulling} refresh={() => {setPulling(true); changed();}} />
    {!practice && !online && tab !== "overview" && tab !== "plans" && <p className="trading-notice" role="status">当前离线，仅显示本次页面已读取的状态。交易操作已停用。</p>}
    {targetCommand && targetAccount === account?.id && <p className="trading-hash">关联指令：{targetCommand}</p>}
    {!account ? <p className="trading-empty" role="status">{readAt ? "当前账户不可用。请核对账户授权。" : !online ? "尚无可显示的账户快照" : ""}</p> : <>
        {(tab==="overview"||tab==="orders"||tab==="plans") && account.unknown_commands?.map(c=>
          <Button key={c.id} variant="outline" onClick={()=>pushPlan(c.plan_id,"event",new URLSearchParams({command:c.id}))}>
            {c.symbol} · 交易结果待核对 · {c.id.slice(-8)}
          </Button>)}
        <TabsPanels>
        <TabsContent value="overview">
          {practice?practice.chart(preset=>setPlanEditor({accountId:account.id,templateStart:false,preset})):<TradingOverview session={session} key={account.id} account={account} online={online} stale={stale} unavailable={stale} active={!route && tab === "overview"} refresh={refresh} changed={changed} openPlans={() => locate("plans", "watch")} openOrders={group => locate("orders", group)} openAttention={() => locate("plans", "attention")} openHistory={() => setTab("events")} verifiedRead={verifiedRead} selectMonth={value => {setMonthlySelection(value); setTab("events");}} />}
        </TabsContent>
        <TabsContent value="plans">
          {tab==="plans" && <PlanDiagnostics account={account} online={online} stale={stale}/>}
          {!account.plans.length && (awaitingSnapshot ? <p className="trading-empty" role="status">正在读取计划…</p> : account.archive_account_ids ? <p className="trading-empty">全部归档视图提供历史订单和盈亏统计。</p> :
            <div className="empty trading-plan-empty" role="status"><CircleCheck size={28} aria-hidden="true" /><h3>暂无交易计划</h3></div>)}
          {!!account.plans.length && <TradingPlanList key={account.id} refresh={refresh} online={online} account={account} stale={stale} plans={account.plans} attentionPlanIds={protectionAttentionPlanIds}
            cursors={account.page?.group_cursors} counts={account.page?.counts} countReady={planPagesCache.current?.accountId === account.id && planPagesCache.current.refresh === refresh}
            open={plan => pushPlan(plan.id, "main", undefined, plan, false, undefined, true)} />}
          {account.page?.cursor && <div ref={pageEnd} aria-hidden="true" />}
        </TabsContent>
        <TabsContent value="orders" className="trading-orders-panel">
          {archived&&<div className="trading-empty">此账户已归档 <Button variant="ghost" onClick={()=>setTab("events")}>查看历史订单</Button></div>}
          {!archived && !verifiedOrders.length && <p className="trading-empty">{awaitingSnapshot || loadingOrders && online ? "正在读取订单…" : account.snapshot.complete ? "本次快照没有持仓或挂单" : "尚无完整的订单快照"}</p>}
          {orderSymbol && <div className="order-symbol-filter"><Button variant="outline" onClick={() => {setOrderSymbol(""); if (surface.current) surface.current.scrollTop = 0;}} aria-label={`清除 ${orderSymbol} 品种筛选`}>{orderSymbol}<X data-icon="inline-end" aria-hidden="true" /></Button></div>}
          {orderSymbol && !awaitingSnapshot && !loadingOrders && !pnl.orders.some(o => o.symbol === orderSymbol && ["position", "pending"].includes(o.status)) && <p className="trading-empty">{pnl.complete ? "该品种暂无持仓或挂单" : "正在读取该品种订单"}</p>}
          {!archived && <TradingOrderList
            orders={orderSymbol ? pnl.orders.filter(o => o.symbol === orderSymbol) : verifiedOrders}
            snapshot={orderSnapshot ?? account.snapshot}
            plans={account.plans}
            complete={orderSymbol ? pnl.complete && !!pnl.snapshotComplete : !!orderSnapshot?.complete && !loadingOrders}
            partial={orderSymbol ? !pnl.complete : loadingOrders}
            outdated={stale || (!!orderSymbol && pnl.outdated) || account.blockers.some(b => b === "SNAPSHOT_STALE" || b === "BRIDGE_OFFLINE")}
            onSelect={order => open({kind: "detail", order})} onOpenPnl={() => setPnlOpen(true)}
          />}
          {!archived && !orderSymbol && loadingOrders && online && <div className="order-page-progress" role="status">
            {pnl.error ? <Button variant="outline" onClick={pnl.retry}>重试读取其余订单</Button> : "正在核对其余订单…"}
          </div>}
        </TabsContent>
        <TabsContent value="events">
          {practice?.result}
          <TradingHistoryPanel plans={historyPlans} setPlans={setHistoryPlans} openFilters={openFilters} key={account.id} account={account} filters={historyFilters} monthly={monthlySelection} clearMonth={() => setMonthlySelection(undefined)} clearSymbol={()=>setHistoryFilters(old=>({...old,symbol:""}))} active={!route && tab === "events" && !filtersOpen && !accountsOpen && !archivePnlOpen} surface={surface} refresh={refresh} online={online||!!practice} openPlan={openPlanHistory} openChart={trade => {
            historyReturnScroll.current = surface.current?.scrollTop ?? 0;
            openChart(trade);
          }}/>
        </TabsContent>
        </TabsPanels>
        </>}
        </div>
      </Tabs>
    </div>
    {account && !archived && <OrderPnlSheet key={account.id} open={pnlOpen} close={() => setPnlOpen(false)} orders={pnl.orders} complete={pnl.complete} snapshotComplete={pnl.snapshotComplete} outdated={pnl.outdated || !online || stale || account.blockers.some(blocker => ["SNAPSHOT_STALE", "BRIDGE_OFFLINE"].includes(blocker))} observedAt={pnl.observedAt} error={pnl.error} retry={pnl.retry} currency={account.identity.currency} selected={orderSymbol} select={symbol => {setOrderSymbol(symbol); setPnlOpen(false); if (surface.current) surface.current.scrollTop = 0;}} />}
    {account&&<ArchivePnlSheet plans={historyPlans && historyFilters.group==="closed" && !account.archive_account_ids} key={account.id} open={archivePnlOpen} close={()=>setArchivePnlOpen(false)} account={account} filters={historyFilters}
      select={symbol=>{setHistoryFilters(old=>({...old,symbol}));setArchivePnlOpen(false);if(surface.current)surface.current.scrollTop=0;}}
      changeGroup={()=>setHistoryFilters(old=>({...old,group:"closed"}))}/>}
    <ArchiveFilters plans={historyPlans && !monthlySelection && !account?.archive_account_ids} accountId={account?.archive_account_ids?.[0] ?? account?.id} accountIds={account?.archive_account_ids} key={filterOpening} open={filtersOpen} value={historyFilters} close={() => setFiltersOpen(false)} apply={value => {setMonthlySelection(undefined); if(value.group!=="closed" || monthlySelection)setHistoryPlans(false); setHistoryFilters(value); setFiltersOpen(false); if (surface.current) surface.current.scrollTop = 0;}} />
    {route && <PlanFullPage entryKey={location.key} positions={planScroll.current} back={backFromPlan} busy={busy} dirty={dirty} allowNavigation={allowPlanNavigation}
      title={ruleHeader?.title && allowedToView ? ruleHeader.title+"规则" : (route.page === "manage" ? undefined : planPageTitles[route.page]) || (plan && allowedToView ? plan.spec.title : "计划详情")}
      subtitle={account && allowedToView ? <div className="trading-plan-subtitle">
        {route.page === "main" || route.page === "manage" ? <AccountIdentity account={account} connection={connection} permission={enabled} /> :
          route.page === "transfer" ? <span>{accountMode(account)} · {account.display_login}</span> :
          plan && route.page === "versions" ? <span>{plan.spec.title} · {accountMode(account)}账户</span> :
          plan && ruleHeader?.order ? <span>{ruleHeader.order.symbol} · #{ruleHeader.order.ticket} · v{plan.approved_version ?? plan.version}</span> : plan && <span>{plan.spec.title} · v{plan.version} · {planPresentation(plan,account,businessNow()).label}</span>}
      </div> : undefined}
      manage={plan && route.page === "main" && plan.state !== "archived" && plan.approved_version && allowedToView
        ? () => pushPlan(plan.id, "manage") : undefined}>
      {footer => allowedToView && waitingForDetail ? (
        <div className="mobile-trading plan-sheet" role="status" aria-label="正在读取计划">
          <div className="oms-overview">
            <section className="hero plan-loading" aria-hidden="true">
              {route.page === "main" && plan && planPresentation(plan).group === "watch" && <strong>下一步</strong>}
              <i/><i/>
              {route.page === "main" && <i className="plan-loading-chart"/>}
              <i/>
            </section>
          </div>
        </div>
      ) : account && plan && allowedToView ? (() => {
        const batch = !!(Object.keys(plan.spec.external ?? {}).length || Object.keys(plan.spec.positions ?? {}).length);
        const continuing = plan.workflow?.phase==="renewal" && new URLSearchParams(location.search).get("renew")==="1";
        const editingBatch = route.page === "edit" && !plan.watch_protection && !continuing && (batch || !!plan.workflow?.controls_enabled &&
          !!plan.managed_positions?.length && (plan.managed_positions.length>1 || !!plan.approved_spec?.steps.some(s=>
            s.condition?.capture || s.condition?.signal || s.module==="add")));
        const usingHandoff = route.page === "join" || route.page === "transfer" || route.page === "review" || editingBatch;
        const routeParams = new URLSearchParams(location.search);
        const accountOrders = verifiedOrders.length || !routeAccount ? verifiedOrders : plan.broker_review?.orders ?? [];
        const editAccount = {...account, snapshot: orderSnapshot ?? account.snapshot};
        if (usingHandoff && (plan.state === "archived" || archived)) return <p role="status">此计划只可查看。</p>;
        if (usingHandoff) return needsOrderRead && !loadedPool && online ? <p role="status">{pnl.error || "正在核对持仓…"}</p> :
          <HoldingHandoff key={location.key} account={editAccount} orders={accountOrders} footer={footer} session={session}
            attemptKey={route.page === "review" || editingBatch ? planCacheKey(account.id, plan.id) :
              JSON.stringify([account.id, plan.id, route.page, routeParams.get("ticket")])}
            disabled={!canReadCurrent || disabled || !detail.fresh || needsOrderRead}
            start={route.page === "review" ? {draft: plan} : {source: plan, join: route.page === "join",
              focusAdd: route.page==="transfer" && routeParams.get("module")==="add",
              edit: editingBatch, ticket: routeParams.get("ticket") ?? undefined}}
            stateChanged={(d, b) => {setDirty(d); setBusy(b);}}
            done={result => {
              session.planDetails.set(planCacheKey(account.id, result.id), result);
              changed();
              if (result.id === plan.id) backFromPlan();
              else pushPlan(result.id, "main", undefined, result, true);
            }} />;
        return <TradingPlanSheet account={account} demo={account.identity.environment==="demo"} instruments={account.snapshot.instruments} key={planCacheKey(account.id, plan.id)} session={session} cached={!!cached || !detail.fresh}
          online={online} page={route.page} params={routeParams} footer={footer}
          replay={replayRecords.current.get(location.state?.replayKey)}
          holdingExpansion={expandedHoldings.current} holdingKey={location.key}
          sourceNames={Object.fromEntries(account.plans.map(item => [item.id, item.spec.title]))}
          navigate={(page, query) => pushPlan(plan.id, page, query)} currency={account.identity.currency}
          exitSources={account.exit_sources} openPlan={openPlanHistory} back={backFromPlan}
          manage={plan.spec.management_rules || plan.spec.positions || plan.spec.external || plan.managed_positions?.length ||
            accountOrders.some(order => order.position?.manager_plan_id === plan.id)
            ? (action, ticket) => pushPlan(plan.id, action, ticket ? new URLSearchParams({ticket}) : undefined) : undefined}
          accountLabel={accountMode(account) + " · " + (account.display_login ?? account.identity.login)}
          accountIdentity={<AccountIdentity account={account} compact />} accountId={account.id} plan={plan} disabled={disabled || !!cached || !detail.fresh || archived || plan.state === "archived"}
          draftDisabled={!canDraft || !detail.fresh || plan.state === "archived"} changed={changed}
          editDraft={draft => setPlanEditor({accountId: account.id, draft, templateStart: false})}
          updated={updated => {
            session.planDetails.set(planCacheKey(account.id, updated.id), updated);
            changed();
          }} openOrder={order => open({kind:"detail", order})} openLogs={openTradingLogs}
          busyChanged={setBusy} dirtyChanged={setDirty} />;
      })() : <div className="plan-detail-card" role="status">
        <p>{!allowedToView || detail.problem?.accessDenied ? "计划不可用，请核对账户授权。"
          : !online ? "离线时暂无这份计划的记录。" : detail.problem ? "暂时无法读取计划。" : "正在读取计划…"}</p>
        {detail.problem && !detail.problem.accessDenied && <Button variant="outline" onClick={detail.retry}>重试</Button>}
      </div>}
    </PlanFullPage>}
    <MobileSheet className={ticket && !historical ? "trading-sheet ticket-sheet" : "trading-sheet"} title={sheetTitle}
      description={sheet?.kind==="handoff" && (sheet.manualOnly || sheetTitle==="转交管理") && account ? accountMode(account)+" · "+account.display_login : ticket && !historical ? (ticket.status==="pending"?"挂单":"持仓")+" · #"+ticket.ticket+" · "+(verifiedTicket?"MT4 已核对":"快照待核对") : undefined}
      open={sheetOpen && !!account && sheetAccountId.current === account.id} dirty={dirty} dismissible={!busy}
      close={() => setSheetOpen(false)} onClosed={() => {
        setDirty(false); setSheet(undefined);
        if (pendingLogs.current) {pendingLogs.current = false; navigate("/more?logs=trading");}
      }}>
      {account && account.id === sheetAccountId.current && detailOrder && <>
        <TradingOrderFacts snapshot={orderSnapshot ?? account.snapshot} order={currentOrder ?? detailOrder}
          currency={account.identity.currency} lotStep={ticketStep} verified={verifiedTicket}>
          {currentOrder && <OrderManagement order={currentOrder} plans={account.plans} disabled={disabled}
            openPlan={openPlanHistory} edit={id=>{setSheetOpen(false);pushPlan(id,"edit");}}
            transfer={()=>open({kind:"handoff",ticket:currentOrder.ticket})}/>}
        </TradingOrderFacts>
        {currentOrder&&<TicketChart account={account} order={currentOrder} online={online}/>}
        {historical && plansForTicket(account.plans, detailOrder.ticket).length > 0 ? <div className="trading-linked-plans"><strong>关联计划</strong>{plansForTicket(account.plans, detailOrder.ticket).map(plan => {
          const presentation = planPresentation(plan,account,businessNow());
          const conflict = Object.hasOwn(plan.broker_review?.protection_conflicts || {}, detailOrder.ticket);
          const protection = conflict ? "券商保护待核对" : plan.watch?.protection_status === "done" ? "计划保护已确认" :
            plan.watch?.protection_status === "sent" ? "计划保护等待券商确认" : plan.watch?.protection_status === "no_improvement" ? "保留现有止损" : "保护状态见计划详情";
          return <div className="trading-linked-plan" key={plan.id}>
            <Button variant="outline" onClick={() => openPlanHistory(plan.id)}>{plan.spec.title}</Button>
            <p><strong>OMS 下一步</strong> · {[presentation.detail,presentation.note].filter(Boolean).join(" · ")}</p>
            <p><strong>计划保护</strong> · {protection}</p>
          </div>;
        })}</div>
          : historical && <p className="more-description">没有足够的指令或券商核对证据关联到计划。</p>}
        {account.plans.flatMap(p => p.commands).filter(c => c.state === "unknown" && c.payload.ticket === detailOrder.ticket).map(c => <div key={c.id} className="trading-review">
          <p role="alert">{actions[c.payload.action]}结果待核对。先在 MT4 查看此订单的当前状态和历史。确认前请勿重复提交。</p>
          <Button variant="outline" onClick={openTradingLogs}>打开交易日志</Button>
          <p className="trading-hash">指令编号 {c.id}</p>
        </div>)}
        {!historical && (currentOrder ? <div className="trading-detail-actions mobile-sheet-actions">
          {currentOrder.status === "position" && (managerId ?
            <Button onClick={()=>openPlanHistory(managerId)}>查看计划</Button> :
            <Button disabled={disabled} onClick={()=>open({kind:"handoff",ticket:currentOrder.ticket})}>托管</Button>)}
          <Button variant="outline" disabled={disabled} onClick={() => open({kind:"order", order:currentOrder, action:"modify"})}>修改</Button>
          <Button variant="outline" disabled={disabled} onClick={() => open({kind:"order", order:currentOrder, action:currentOrder.status === "pending" ? "cancel" : "close"})}>{currentOrder.status === "pending" ? "撤单" : "平仓"}</Button>
        </div> : loadingOrders ? <p role="status">{pnl.error||"正在核对其余持仓…"}</p> : <p role="status">此订单已不在当前快照中。</p>)}
      </>}
      {sheet?.kind==="handoff" && !loadedPool && needsOrderRead && <p role="status">{pnl.error||"正在核对其余持仓…"}</p>}
      {account && account.id === sheetAccountId.current && sheet?.kind === "handoff" && (!needsOrderRead || loadedPool) && <HoldingHandoff account={{...account,snapshot:orderSnapshot ?? account.snapshot}}
        orders={verifiedOrders}
        disabled={disabled || !online || stale || loadingOrders} start={sheet} stateChanged={(d,b) => { setDirty(d); setBusy(b); }}
        done={plan => { if ((routeAccount ?? activeAccount.current) === account.id) {changed();openPlanHistory(plan.id); } }} />}
      {account && account.id === sheetAccountId.current && sheet?.kind === "order" && <TradingOrderSheet key={`${sheet.action}-${sheet.order?.ticket || "new"}`} account={account} online={canReadCurrent} executable={!disabled} manage={sheet.manage} order={sheet.order} action={sheet.action} changed={changed} stateChanged={(d, b) => { setDirty(d); setBusy(b); }} />}
    </MobileSheet>
    {morePlans&&account&&!virtual&&<MobileSheet title="更多计划操作" className="trading-sheet" close={()=>showMorePlans(false)}><PlanValidation account={account}/></MobileSheet>}
    <MobileSheet className="trading-sheet create-plan-menu" title="新建交易计划"
      description={account ? accountMode(account)+" · "+(account.display_login ?? account.identity.login) : undefined}
      open={createMenu} close={() => setCreateMenu(false)} onClosed={() => {
      const selected = pendingCreate.current; pendingCreate.current = undefined;
      if (selected && account && canDraft) {
        if (selected === "holding") {
          open({kind:"handoff",manualOnly:true});
          return;
        }
        planListScroll.current = surface.current?.scrollTop ?? 0;
        setLoadedPool(false);
        setPlanEditor({ accountId: account.id, templateStart: selected === "template" });
      }
    }}>
      <div className="trading-entry-section">
        <EntryGroup>
          <EntryRow icon={Plus} title="新建计划" hint={account?.watch_v1?"趋势线触价挂单，可设置保本和止盈":"按需设置入场、保护、加仓和平仓"}
            onClick={() => {pendingCreate.current="new"; setCreateMenu(false);}} />
          <EntryRow icon={Layers} title="已有持仓" hint="选择未托管持仓，交给新计划或已有计划"
            onClick={() => {pendingCreate.current="holding"; setCreateMenu(false);}} />
          {!account?.watch_v1&&<EntryRow icon={LayoutTemplate} title="从模板创建" hint="选择整份计划，再调整参数"
            onClick={() => {pendingCreate.current="template"; setCreateMenu(false);}} />}
        </EntryGroup>
      </div>
    </MobileSheet>
    <MobileSheet className="trading-sheet" title={switchAccount && switchRequest ? (switchRequest.enabled ? "启用账户交易" : "关闭账户交易") : "选择交易账户"}
      open={accountsOpen && !!account} dismissible={!switchBusy} close={closeAccounts}>
      {switchAccount && switchRequest ? <div className="mobile-trading">
        <AccountIdentity account={switchAccount} compact />
        <p>{switchRequest.enabled ? "开启后，可执行此账户已批准的计划。草稿仍需批准，已停止的计划需手动恢复。"
          : "关闭后将停止计划管理和未发送的指令。已发送的指令仍可能成交，券商已有持仓、挂单和止损止盈继续有效。"}</p>
        {switchError && <p role="alert">{switchError}</p>}
        <div className="trading-form-actions">
          <Button variant="outline" disabled={switchBusy} onClick={() => setSwitchRequest(undefined)}>取消</Button>
          <Button disabled={switchBusy || !online || stale} onClick={async () => {
            if (switchBusy) return;
            setSwitchBusy(true); setSwitchError("");
            try {
              const saved = await trading.execution(switchAccount, switchRequest.enabled, switchRequest.key);
              setAccounts(items => items.map(a => a.id === saved.id ? { ...a, enabled: saved.enabled } : a));
              setSwitchRequest(undefined); changed();
            } catch (e) { setSwitchError(errorMessage(e)); }
            finally { setSwitchBusy(false); }
          }}>{switchBusy ? "处理中…" : `确认${switchRequest.enabled ? "启用" : "关闭"}${accountMode(switchAccount)}交易`}</Button>
        </div>
      </div> : <EntryGroup><RadioGroup value={accountId} aria-label="选择交易账户" className="trading-account-list"
        onValueChange={value => {
          const id = String(value);
          if(id!==ARCHIVE_ALL_ID&&accounts.some(a=>a.id===id&&a.identity.environment==="archived"))setArchiveAccountsExpanded(true);
          session.preferred = id;
          selectAccount(id);
          if (session.profile) void writeSnapshot(session.profile, accountPreference, id).catch(() => {});
        }}>
        {orderedAccounts.map(a => {
          const rowConnection = connectionFor(a);
          const aggregate = a.id === ARCHIVE_ALL_ID;
          const archiveChild = a.identity.environment === "archived" && !aggregate;
          return <div className="trading-account-choice" data-archive-child={archiveChild || undefined} key={a.id}>
            <RadioGroupItem value={a.id} variant="row" aria-label={`${accountMode(a)} ${a.identity.currency} ${a.identity.broker} ${a.display_login ?? a.identity.login}，${a.identity.environment === "archived" ? `${a.archive_first_year ? a.archive_first_year + " 年起，" : ""}已归档` : rowConnection.label}`}
              onClick={() => { if (a.id === accountId) closeAccounts(); }}>
              <AccountIdentity account={a} connection={rowConnection} />
            </RadioGroupItem>
            {aggregate&&<Button type="button" variant="ghost" className="trading-archive-expand"
              aria-label={`${archiveAccountsExpanded ? "收起单独账户" : "展开单独账户"} · ${archivedAccounts.length}`}
              aria-expanded={archiveAccountsExpanded} onClick={()=>setArchiveAccountsExpanded(value=>!value)}>
              {archivedAccounts.length} 个
              <ChevronDown aria-hidden="true" data-expanded={archiveAccountsExpanded||undefined}/>
            </Button>}
            {a.identity.environment!=="archived" && typeof a.enabled === "boolean" && <label className="trading-account-permission">
              <Switch size="lg" checked={a.enabled} disabled={!online || stale || switchBusy}
                aria-label={`${accountMode(a)} ${a.identity.currency} ${a.display_login ?? a.identity.login} 交易许可`}
                onCheckedChange={next => {
                  setSwitchError(""); setSwitchRequest({ accountId: a.id, enabled: next, key: crypto.randomUUID() });
                }} />
            </label>}
          </div>;
        })}
      </RadioGroup></EntryGroup>}
    </MobileSheet>
    </ShowLinkedOrder.Provider>
    </MobileOverlaysProvider>
    <MobileOverlaysProvider suspended={chartVisible}>
    {account && linked?.account_id===account.id &&
      <LinkedOrderSheet accountId={account.id} online={online} order={linked} close={()=>setLinked(undefined)}
        openChart={trade=>{historyReturnScroll.current=surface.current?.scrollTop??0;openChart(trade);}}/>}
    </MobileOverlaysProvider>
  </section></SnapshotContext.Provider>;
}
