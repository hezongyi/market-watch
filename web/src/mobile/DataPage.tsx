import { displayTime } from "./displayTime";
import { logEvent } from "./logs";
import SymbolIdentityRow from "./SymbolIdentityRow";
import { sourceLabel, configurationDifference } from "./marketIdentity";
import { SymbolSearchPanel, SymbolSearchRow } from "./SymbolSearch";
import { useSymbolSearch } from "./useSymbolSearch";
import { watchSymbolPage } from "./watchSymbolSearch";
import {
  SymbolSearchFilters,
  WatchFilterSheet,
  type SymbolSearchFilterState,
} from "./SymbolSearchFilters";
import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api";
import {
  ChevronRight,
  Search,
  SlidersHorizontal,
  Plus,
  Check,
  ListTodo,
  Radio,
  Database,
  Info,
} from "lucide-react";
import {
  profileActive,
  readSnapshot,
  writeSnapshot,
  type Profile,
} from "./cache";
import { seriesIdentity } from "./market";
import {
  addSymbol,
  allSymbols,
  saveWatchlists,
  watchContent,
  watchPreference,
  type WatchPreference,
  type WatchList,
} from "./watchlists";
import MobileSheet from "./MobileSheet";
import { Button as MobileButton } from "./components/ui/button";
import { MobileFullPage, MobileOverlaysProvider } from "./WatchOverlays";
import { Badge } from "./components/ui/badge";
import {
  Card,
  CardHeader,
  CardTitle,
  CardDescription,
  CardContent,
  CardFooter,
} from "./components/ui/card";
import { Alert, AlertTitle, AlertDescription } from "./components/ui/alert";
import {
  Collapsible,
  CollapsibleTrigger,
  CollapsibleContent,
} from "./components/ui/collapsible";
import {
  InputGroup,
  InputGroupInput,
  InputGroupAddon,
} from "./components/ui/input-group";
import { ToggleGroup, ToggleGroupItem } from "./components/ui/toggle-group";
import {
  DataEmpty as MobileEmpty,
  DataLoading as MobileLoading,
} from "./DataStates";

import DataManagedPage from "./DataManagedPage";
import {
  actionableRow,
  continuationLabel,
  loadManaged,
  marketType,
  rowKey,
  type MarketRow as Row,
} from "./dataMarkets";

const dateTime = (value: number) => displayTime(value);

const sources = [
  ["", "全部来源"],
  ["oanda", "OANDA"],
  ["dukascopy", "Dukascopy"],
  ["fxcm", "FXCM"],
  ["binance", "Binance"],
  ["yahoo", "Yahoo"],
  ["akshare", "AKShare"],
];

// Keep backend statuses explicit without suggesting configuration proves readiness.
function statusLabel(status?: string) {
  const labels: Record<string, string> = {
    supported: "支持原生周期",
    supported_when_enabled: "启用后支持",
    symbol_probe_required: "需按品种核验",
    complete: "完整分区",
    partial: "部分目录",
    failed: "读取失败",
    published: "已发布",
    preparing: "准备中",
    running: "执行中",
    queued: "排队中",
    cancelled: "已取消",
    paused: "已暂停",
    available: "可用",
    needs_maintenance: "待维护",
    connected: "已连接",
    recovering: "恢复中",
    disconnected: "已断开",
    inactive: "采集未活动",
    closed: "闭市",
  };
  return status ? labels[status] || status : "状态待确认";
}

type DataPageProps = {
  returnToMore?(): void;
  profile: Profile;
  online: boolean;
  visible: boolean;
  open(ticker: string): void;
  report(message: string): void;
  searchMode?: boolean;
  initialGroup?: string;
  initialDetail?: Row;
  watchKeys?: Record<string, { key?: string }>;
  setSaving?(busy: boolean): void;
  detailClosed?(): void;
  searchFilters?: SymbolSearchFilterState;
};

export default function DataPage(props: DataPageProps) {
  if (props.searchMode) return <DataContent {...props} />;
  return (
    <section
      hidden={!props.visible}
      className="mobile-content mobile-data mobile-controls"
    >
      <MobileOverlaysProvider>
        <DataManagedPage
          key={JSON.stringify([
            props.profile.origin,
            props.profile.subject,
            props.profile.generation,
          ])}
          {...props}
        />
      </MobileOverlaysProvider>
    </section>
  );
}

function DataContent({
  profile,
  online,
  visible,
  open,
  report,
  searchMode = false,
  initialGroup = "",
  initialDetail,
  watchKeys,
  setSaving,
  detailClosed,
  searchFilters,
}: DataPageProps) {
  const [query, setQuery] = useState("");
  const [detailsOpen, setDetailsOpen] = useState(!!initialDetail);
  const [detailRetry, setDetailRetry] = useState(0);
  const [selected, setSelected] = useState<Row | undefined>(initialDetail),
    [detail, setDetail] = useState<any>(),
    [detailError, setDetailError] = useState("");
  const [groups, setGroups] = useState<WatchList[]>([]);
  const [target, choose] = useState(initialGroup),
    [choosing, picker] = useState(false);
  const targetGroup = target || groups[0]?.id || "";
  const viewed = useRef<Row[]>([]);
  const [terms, words] = useState<string[]>([]),
    [recent, browse] = useState<Row[]>([]);
  useEffect(() => {
    void readSnapshot<string[]>(profile, "watch-terms-v1")
      .then((r) => r && words(r.value))
      .catch(() => {});
    void readSnapshot<Row[]>(profile, "watch-recent-v1")
      .then((r) => {
        if (r) {
          viewed.current = r.value;
          browse(r.value);
        }
        if (initialDetail) remember(initialDetail);
      })
      .catch(() => {});
  }, []);
  function remember(row?: Row) {
    const term = query.trim();
    if (term) {
      const next = [term, ...terms.filter((t) => t !== term)].slice(0, 5);
      words(next);
      void writeSnapshot(profile, "watch-terms-v1", next).catch(() => {});
    }
    if (row) {
      const { watchKeys: _, ...summary } = row;
      const next = [
        summary,
        ...viewed.current.filter((r) => rowKey(r) !== rowKey(row)),
      ].slice(0, 4);
      viewed.current = next;
      void writeSnapshot(profile, "watch-recent-v1", next).catch(() => {});
    }
  }

  const filtering = !!(
    query.trim() ||
    searchFilters?.value.source ||
    searchFilters?.value.category
  );
  const [versions, setVersions] = useState<any[]>();
  const [favorites, setFavorites] = useState<string[]>([]),
    [busy, setBusy] = useState(false),
    [added, setAdded] = useState(false);
  const [support, setSupport] = useState<{
    title: string;
    rows: any[];
    page: number;
    total?: number;
  }>();
  const [toolsOpen, setToolsOpen] = useState(false);
  const [supportOpen, setSupportOpen] = useState(false),
    [supportLoading, setSupportLoading] = useState(false),
    [supportError, setSupportError] = useState("");
  const [versionsOpen, setVersionsOpen] = useState(false),
    [versionsLoading, setVersionsLoading] = useState(false),
    [versionsError, setVersionsError] = useState("");
  const supportRequest = useRef<AbortController | undefined>(undefined),
    versionsRequest = useRef<AbortController | undefined>(undefined);
  const afterTools = useRef<(() => void) | undefined>(undefined),
    afterDetails = useRef<(() => void) | undefined>(undefined),
    afterVersions = useRef<(() => void) | undefined>(undefined);
  const adding = useRef(false);
  const membershipEpoch = useRef(0);
  const retained = useRef(new Map<string, string>());
  useEffect(
    () => () => {
      supportRequest.current?.abort();
      versionsRequest.current?.abort();
    },
    [],
  );
  const result = useSymbolSearch<Row>({
    profile,
    queryKey: JSON.stringify(["watch-unified-v4", query, searchFilters?.value]),
    active: visible && !initialDetail && !detailsOpen,
    online,
    identity: rowKey,
    fetchPage: (cursor, signal) =>
      watchSymbolPage(
        query,
        cursor,
        signal,
        [...retained.current.values()],
        searchFilters?.value,
      ),
  });
  useEffect(() => {
    if (!visible || !online) return;
    const controller = new AbortController();
    const epoch = ++membershipEpoch.current;
    void api<WatchPreference[]>(
      "/advanced-charts/preferences",
      undefined,
      controller.signal,
    )
      .then((rows) => {
        if (!controller.signal.aborted && epoch === membershipEpoch.current) {
          const content = watchContent(watchPreference(rows));
          setFavorites(allSymbols(content));
          setGroups(content.lists);
          choose((old) => old || content.lists[0]?.id || "");
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted && navigator.onLine)
          report(String(error));
      });
    return () => controller.abort();
  }, [visible, online, report, detailsOpen]);
  useEffect(() => {
    if (!selected || !detailsOpen) return;
    const controller = new AbortController();
    setDetail(undefined);
    setDetailError("");
    setAdded(favorites.includes(selected.ticker));
    const name = "data-detail:two-kinds:" + rowKey(selected);
    void (async () => {
      try {
        const cached = await readSnapshot<any>(profile, name);
        if (controller.signal.aborted) return;
        if (cached) setDetail({ ...cached.value, cachedAt: cached.readAt });
        if (!online) return;
        const current = selected.managed
          ? await loadManaged(selected, controller.signal)
          : selected;
        const identity = seriesIdentity(current.ticker);
        const meta = current.ticker
          ? await api<any>(
              "/market-data/resolve",
              { ...identity, timeframe: current.frames?.[0] || "M1" },
              controller.signal,
            )
          : {};
        let extra: any = {};
        if (
          current.ticker &&
          identity.series_kind === "composite" &&
          meta.created !== false
        )
          extra = await api(
            "/market-data/composites/" +
              encodeURIComponent(identity.instrument),
            undefined,
            controller.signal,
          );
        else if (current.ticker && identity.series_kind === "history")
          extra = await api(
            "/market-data/versions/" + encodeURIComponent(identity.instrument),
            undefined,
            controller.signal,
          );
        const value = {
          ...current,
          ...extra,
          ...meta,
          ticker: current.ticker,
          selection_key: rowKey(selected),
          ...(extra.active_revision_id
            ? { active_revision_id: extra.active_revision_id }
            : {}),
          revision: extra.revision,
          periods: current.managed ? current.periods : extra.periods,
          preparation: extra.preparation,
          mapping: extra.mapping,
        };
        if (controller.signal.aborted) return;
        setDetail(value);
        await writeSnapshot(profile, name, value).catch(() => {});
      } catch (error) {
        if (!controller.signal.aborted) {
          setDetailError(errorMessage(error));
        }
      }
    })();
    return () => controller.abort();
  }, [
    selected && rowKey(selected),
    detailsOpen,
    detailRetry,
    online,
    profile.origin,
    profile.subject,
    report,
  ]);
  async function add(row: Row) {
    setDetailError("");
    if (!online || adding.current) return;
    ++membershipEpoch.current;
    adding.current = true;
    setBusy(true);
    setSaving?.(true);
    try {
      remember();
      row = await actionableRow(row);
      if (!profileActive(profile)) return;
      result.update((item) => (rowKey(item) === rowKey(row) ? row : item));
      const baseline = watchPreference(
        await api<WatchPreference[]>("/advanced-charts/preferences"),
      );
      if (!profileActive(profile)) return;
      const content = watchContent(baseline);
      if (targetGroup && !content.lists.some((g) => g.id === targetGroup)) {
        setGroups(content.lists);
        choose("");
        picker(true);
        throw Error("目标分组已删除，请重新选择");
      }
      if (allSymbols(content).includes(row.ticker)) {
        retained.current.set(rowKey(row), row.ticker);
        setFavorites(allSymbols(content));
        setGroups(content.lists);
        setAdded(true);
        return;
      }
      const saved = await saveWatchlists(
        api,
        baseline,
        addSymbol(content, row.ticker, targetGroup, true),
      );
      if (!profileActive(profile)) return;
      retained.current.set(rowKey(row), row.ticker);
      setFavorites(allSymbols(watchContent(saved)));
      setGroups(watchContent(saved).lists);
      setAdded(true);
      await writeSnapshot(profile, "watchlists", saved).catch(() =>
        report("自选已保存，本机快照未更新"),
      );
      dispatchEvent(new Event("mw-mobile-watchlists-changed"));
      const savedLists = watchContent(saved).lists;
      const savedGroup =
        savedLists.find((list) => list.id === targetGroup) || savedLists[0];
      logEvent({
        module: "自选",
        action: "添加自选",
        object: row.code || row.ticker,
        message: "已加入 · " + (savedGroup?.title || "自选列表"),
        result: "success",
      });
    } catch (error) {
      setDetailError(errorMessage(error));
      report(String(error));
    } finally {
      adding.current = false;
      setBusy(false);
      setSaving?.(false);
    }
  }
  const detailTicker =
    detail && selected && detail.selection_key === rowKey(selected)
      ? detail.ticker
      : selected?.managed
        ? ""
        : selected?.ticker;
  useEffect(() => {
    setAdded(!!detailTicker && favorites.includes(detailTicker));
  }, [detailTicker, targetGroup, groups, favorites]);
  async function openRow(row: Row, fromDetails = false) {
    setDetailError("");
    if (adding.current) return;
    adding.current = true;
    setBusy(true);
    setSaving?.(true);
    try {
      const current = await actionableRow(row);
      if (!profileActive(profile)) return;
      if (fromDetails) showChart(current.ticker);
      else open(current.ticker);
    } catch (error) {
      setDetailError(errorMessage(error));
      report(errorMessage(error));
    } finally {
      adding.current = false;
      setBusy(false);
      setSaving?.(false);
    }
  }
  async function statuses(title: string, pageNumber = 1) {
    if (!online) {
      report("连接核验后可读取最新任务与来源状态");
      return;
    }
    supportRequest.current?.abort();
    const controller = new AbortController();
    supportRequest.current = controller;
    setSupport({ title, rows: [], page: pageNumber });
    setSupportOpen(true);
    setSupportLoading(true);
    setSupportError("");
    try {
      const params = new URLSearchParams({
        page: String(pageNumber),
        page_size: "20",
        query,
      });
      if (title === "来源状态") {
        const [capabilities, directory, live] = await Promise.all([
          api<any[]>("/market-data/sources", undefined, controller.signal),
          api<any[]>(
            "/market-data/catalog/directory-status",
            undefined,
            controller.signal,
          ),
          api<any>("/market-data/live/status", undefined, controller.signal),
        ]);
        if (controller.signal.aborted) return;
        setSupport({
          title,
          rows: [
            ...capabilities.map((row) => ({
              ...row,
              id: "capability:" + row.source,
              display_symbol:
                sources.find(([key]) => key === row.source)?.[1] || row.source,
              category: "来源能力",
            })),
            ...(Array.isArray(directory) ? directory : []).map((row) => ({
              ...row,
              id: ["directory", row.source, row.scope, row.partition].join(":"),
              display_symbol:
                sources.find(([key]) => key === row.source)?.[1] || row.source,
              category: "目录同步",
            })),
            {
              ...live.provider,
              id: "live:provider",
              display_symbol: "OANDA · Practice",
              category: "实时配置",
              status:
                live.provider.configured === false
                  ? "来源未配置"
                  : live.provider.authentication_hold
                    ? "鉴权暂停"
                    : live.provider.error
                      ? "来源异常"
                      : live.provider.configured
                        ? "已配置 · 连接以品种状态为准"
                        : "配置状态未提供",
            },
            ...(live.datasets || []).map((row: any) => ({
              ...row,
              id: "live:" + row.dataset_id,
              category: "品种实时状态",
              status: row.authentication_hold
                ? "鉴权暂停"
                : row.market_session === "closed"
                  ? "闭市"
                  : row.connection || "连接待确认",
            })),
          ],
          page: 1,
        });
      } else {
        const value = await api<any>(
          title === "任务记录"
            ? "/market-data/center/tasks?" + params
            : "/market-data/center/datasets?" + params,
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setSupport({
          title,
          rows: value.items || [],
          page: pageNumber,
          total: value.total,
        });
      }
    } catch (error) {
      if (!controller.signal.aborted) setSupportError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setSupportLoading(false);
    }
  }
  async function loadVersions(datasetId: string) {
    if (!online) return;
    versionsRequest.current?.abort();
    const controller = new AbortController();
    versionsRequest.current = controller;
    setVersionsOpen(true);
    setVersions(undefined);
    setVersionsLoading(true);
    setVersionsError("");
    try {
      const rows = await api<any[]>(
        "/market-data/versions?dataset_id=" + encodeURIComponent(datasetId),
        undefined,
        controller.signal,
      );
      if (!controller.signal.aborted) setVersions(rows);
    } catch (error) {
      if (!controller.signal.aborted) setVersionsError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setVersionsLoading(false);
    }
  }
  function showChart(ticker: string) {
    afterDetails.current = () => open(ticker);
    setDetailsOpen(false);
  }
  const projection = result.items.reduce<Record<string, string>>(
    (keys, r) => Object.assign(keys, r.watchKeys),
    {},
  );
  function membership(row: Row) {
    const ticker = retained.current.get(rowKey(row)) || row.ticker;
    const lookup = (id: string) => projection[id] || watchKeys?.[id]?.key;
    const key = row.managed ? "dataset:" + row.dataset_id : lookup(ticker);
    return groups.filter((g) =>
      g.symbols.some((t) => t === ticker || (!!key && lookup(t) === key)),
    );
  }
  const searchItems = result.items.filter(
    (row) =>
      filtering || retained.current.has(rowKey(row)) || !membership(row).length,
  );
  const typeName = marketType;
  const displaySource = (row: Row) =>
    sourceLabel(
      row.source_display ||
        sources.find(([value]) => value === row.source)?.[1] ||
        row.source,
    );
  const panelError = (message: string, retry: () => void) => (
    <Alert variant="destructive" className="data-feedback">
      <Info aria-hidden="true" />
      <AlertTitle>暂时无法读取</AlertTitle>
      <AlertDescription>{message}</AlertDescription>
      <MobileButton variant="outline" onClick={retry}>
        重试读取
      </MobileButton>
    </Alert>
  );
  const listing = (
    <SymbolSearchPanel
      query={query}
      resetKey={JSON.stringify([query, searchFilters?.value])}
      maxLength={90}
      onQuery={setQuery}
      label="搜索代码或中文"
      enhancedFilters={
        <>
          <div className="wa-flex">
            <MobileButton
              variant="plain"
              disabled={busy || groups.length < 2}
              onClick={() => picker(true)}
            >
              加入 ·{" "}
              {groups.find((g) => g.id === targetGroup)?.title ||
                "自选列表（首次创建）"}{" "}
              {groups.length > 1 ? "⌄" : ""}
            </MobileButton>
          </div>
          {searchFilters && (
            <SymbolSearchFilters
              state={{ ...searchFilters, expanded: false }}
            />
          )}
        </>
      }
      active={visible && !detailsOpen}
      online={online}
      loading={result.loading}
      loaded={result.loaded}
      error={result.error}
      retry={result.retry}
      hasNext={!!result.next}
      loadNext={result.loadNext}
    >
      {!filtering && terms.length > 0 && (
        <>
          <small>最近搜索</small>
          <div className="wa-chips">
            {terms.map((t) => (
              <MobileButton variant="plain" key={t} onClick={() => setQuery(t)}>
                {t}
              </MobileButton>
            ))}
          </div>
        </>
      )}
      {!filtering && recent.length > 0 && (
        <>
          <small>最近浏览</small>
          <div className="wa-card wa-history">
            {recent.map((r) => {
              const owners = membership(r);
              const code = r.display_symbol || r.symbol || r.ticker;
              return (
                <div className="wa-line" key={rowKey(r)}>
                  <MobileButton
                    className="wa-name"
                    variant="plain"
                    onClick={() => {
                      remember(r);
                      setSelected(r);
                      setDetailsOpen(true);
                    }}
                  >
                    <span>
                      {code}
                      <small>
                        {[r.instrument_name || r.description, displaySource(r)]
                          .filter(Boolean)
                          .join(" · ")}
                      </small>
                    </span>
                  </MobileButton>
                  {!!owners.length && (
                    <span className="wa-owner">
                      {owners[0].title}
                      {owners.length > 1 ? " +" + (owners.length - 1) : ""}
                    </span>
                  )}
                  <MobileButton
                    variant="plain"
                    size="icon"
                    aria-label={(owners.length ? "已加入 " : "加入 ") + code}
                    disabled={busy || !online || !!owners.length}
                    onClick={() => void add(r)}
                  >
                    {owners.length ? <Check /> : <Plus />}
                  </MobileButton>
                </div>
              );
            })}
          </div>
        </>
      )}
      {detailError && !detailsOpen && (
        <p className="mobile-inline-error" role="alert">
          {detailError}
        </p>
      )}
      {result.loaded && !searchItems.length && (
        <MobileEmpty title="没有符合条件的行情">
          尝试其他代码或中文名称。
        </MobileEmpty>
      )}
      {!filtering && !!searchItems.length && <small>更多品种</small>}
      <div className="symbol-search-results">
        {searchItems.map((row) => {
          const owners = membership(row);
          const present = owners.length > 0;
          return (
            <SymbolSearchRow
              key={rowKey(row)}
              onSelect={() => {
                remember(row);
                setSelected(row);
                setDetailsOpen(true);
              }}
              action={
                <MobileButton
                  variant="ghost"
                  size="icon"
                  className="symbol-search-add"
                  aria-label={
                    present
                      ? "已添加 " + (row.display_symbol || row.symbol)
                      : "添加 " + (row.display_symbol || row.symbol)
                  }
                  disabled={!online || busy || present}
                  onClick={() => void add(row)}
                >
                  {present ? (
                    <Check aria-hidden="true" />
                  ) : (
                    <Plus aria-hidden="true" />
                  )}
                </MobileButton>
              }
            >
              {present && (
                <small className="wa-owner">
                  已加入 · {owners[0].title}
                  {owners.length > 1 ? " +" + (owners.length - 1) : ""}
                </small>
              )}
              <SymbolIdentityRow
                row={row}
                code={row.display_symbol || row.symbol || row.ticker}
                name={row.instrument_name || row.description || ""}
                custom={!!row.managed}
                configuration={
                  row.managed
                    ? configurationDifference(
                        row,
                        searchItems.filter(
                          (other) =>
                            other.managed &&
                            other.display_symbol === row.display_symbol &&
                            other.source === row.source,
                        ),
                      )
                    : ""
                }
              />
            </SymbolSearchRow>
          );
        })}
      </div>
    </SymbolSearchPanel>
  );
  return (
    <section
      hidden={!visible}
      className={
        searchMode
          ? "mobile-search-content mobile-data-surface"
          : "mobile-data-body mobile-data-surface"
      }
    >
      {!searchMode && (
        <header className="mobile-title data-title">
          <div>
            <h1>数据</h1>
            <small>查找行情，查看数据与来源</small>
          </div>
          <MobileButton
            variant="ghost"
            size="icon"
            aria-label="任务与来源"
            aria-haspopup="dialog"
            aria-expanded={toolsOpen}
            onClick={() => setToolsOpen(true)}
          >
            <SlidersHorizontal aria-hidden="true" />
          </MobileButton>
        </header>
      )}
      {!initialDetail && (
        <div
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) remember();
          }}
        >
          {listing}
        </div>
      )}
      {choosing && (
        <MobileSheet title="加入分组" close={() => picker(false)}>
          <div className="wa-card">
            {groups.map((g) => (
              <MobileButton
                key={g.id}
                variant="plain"
                aria-pressed={g.id === targetGroup}
                onClick={() => {
                  choose(g.id);
                  picker(false);
                }}
              >
                {g.title}
              </MobileButton>
            ))}
          </div>
        </MobileSheet>
      )}
      {searchFilters?.expanded && <WatchFilterSheet state={searchFilters} />}
      <MobileSheet
        title="任务与来源"
        open={toolsOpen}
        close={() => setToolsOpen(false)}
        onClosed={() => {
          const next = afterTools.current;
          afterTools.current = undefined;
          next?.();
        }}
      >
        <div className="data-tools">
          {[
            {
              title: "任务记录",
              description: "查看数据准备与同步进度",
              icon: ListTodo,
            },
            {
              title: "来源状态",
              description: "来源能力、目录与实时连接",
              icon: Radio,
            },
            {
              title: "自建维护",
              description: "查看维护配置与最近执行",
              icon: Database,
            },
          ].map(({ title, description, icon: Icon }) => (
            <MobileButton
              variant="ghost"
              aria-label={title}
              key={title}
              onClick={() => {
                afterTools.current = () => void statuses(title);
                setToolsOpen(false);
              }}
            >
              <span className="data-tool-icon">
                <Icon aria-hidden="true" />
              </span>
              <span>
                <strong>{title}</strong>
                <small>{description}</small>
              </span>
              <ChevronRight aria-hidden="true" />
            </MobileButton>
          ))}
        </div>
      </MobileSheet>
      {selected && (
        <MobileFullPage
          title="行情详情"
          open={detailsOpen}
          dismissible={!busy}
          close={() => setDetailsOpen(false)}
          onClosed={() => {
            setSelected(undefined);
            detailClosed?.();
            const next = afterDetails.current;
            afterDetails.current = undefined;
            next?.();
          }}
        >
          <div className="data-details">
            <div className="data-detail-heading">
              <h3>
                {selected.display_symbol || selected.symbol || selected.ticker}
              </h3>
              <Badge variant="secondary">{typeName(selected)}</Badge>
            </div>
            <p className="data-detail-name">
              {selected.instrument_name ||
                selected.description ||
                displaySource(selected)}
            </p>
            {selected.watchReadAt > 0 && (
              <p className="wa-time">
                最近报价 · {dateTime(selected.watchReadAt)}
              </p>
            )}
            {detail?.cachedAt && (!online || detailError) && (
              <Alert className="data-feedback" role="status">
                <AlertTitle>上次读取的详情</AlertTitle>
                <AlertDescription>
                  {dateTime(detail.cachedAt)} · 当前待确认
                </AlertDescription>
              </Alert>
            )}
            {detailError &&
              panelError(detailError, () => {
                setDetailRetry((v) => v + 1);
              })}
            {!detail &&
              !detailError &&
              (online ? (
                <MobileLoading label="正在读取详情…" rows={2} />
              ) : (
                <MobileEmpty offline title="没有详情缓存">
                  连接恢复后自动读取。
                </MobileEmpty>
              ))}
            {detail && (
              <>
                <dl className="mobile-facts data-facts">
                  {[
                    [
                      "行情来源",
                      displaySource({
                        ticker: selected.ticker,
                        source_display: detail.source_display,
                        source: detail.historical_source || detail.source,
                      }) || displaySource(selected),
                    ],
                    [
                      "采集通道",
                      detail.mobile_identity?.channel ||
                        (detail.source === "akshare" ? "AKShare" : undefined),
                    ],
                    ["完整代码", detail.mobile_identity?.provider_symbol],
                    ["类别", detail.mobile_identity?.category],
                    [
                      "数据状态",
                      detail.cachedAt
                        ? !online
                          ? "离线"
                          : detailError
                            ? "核验失败"
                            : "核验中"
                        : selected.ticker.startsWith("MWP:")
                          ? "目录可查询"
                          : statusLabel(
                              detail.status ||
                                detail.preparation_status ||
                                detail.availability,
                            ),
                    ],
                    [
                      "价格口径",
                      detail.price_basis_display ||
                        (
                          {
                            bid: "买价",
                            ask: "卖价",
                            mid: "中间价",
                            last: "成交价",
                          } as Record<string, string>
                        )[detail.basis] ||
                        detail.basis,
                    ],
                    [
                      "历史区间",
                      (detail.start ?? detail.revision?.history_start) != null
                        ? `${dateTime(detail.start ?? detail.revision.history_start)} — ${dateTime(detail.end ?? detail.revision.history_end)}`
                        : undefined,
                    ],
                    [
                      "实时接续",
                      (detail.continuation
                        ? continuationLabel(detail.continuation.status)
                        : "") ||
                        detail.realtime_source_display ||
                        detail.mapping?.source_display ||
                        detail.live_source,
                    ],
                    [
                      "接续来源",
                      sourceLabel(
                        detail.live_source_display ||
                          detail.mapping?.source_display,
                      ),
                    ],
                    [
                      "拼接点",
                      detail.revision?.seam
                        ? dateTime(detail.revision.seam)
                        : undefined,
                    ],
                  ]
                    .filter(([, value]) => value)
                    .map(([label, value]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>{value}</dd>
                      </div>
                    ))}
                </dl>
                <h4>可用周期</h4>
                <div className="mobile-chip-list data-periods">
                  {(detail.frames || detail.timeframes || [])
                    .filter((frame: any) => typeof frame === "string")
                    .map((frame: string) => (
                      <Badge variant="outline" key={frame}>
                        {frame}
                      </Badge>
                    ))}
                </div>
                {!(detail.frames || detail.timeframes || []).length && (
                  <p className="mobile-rows-note">暂无已确认周期</p>
                )}
                {detail.selectionError && (
                  <p className="mobile-rows-note" role="status">
                    {detail.selectionError}
                  </p>
                )}
                {detail.periods?.map((period: any) => (
                  <p className="data-period-status" key={period.timeframe}>
                    {period.timeframe} · {statusLabel(period.status)} ·{" "}
                    {period.rows ?? period.available_rows ?? "未知"} 根
                  </p>
                ))}
                <Collapsible className="data-identity">
                  <CollapsibleTrigger render={<MobileButton variant="ghost" />}>
                    <span>数据身份与修订</span>
                    <ChevronRight aria-hidden="true" />
                  </CollapsibleTrigger>
                  <CollapsibleContent className="watch-collapse-panel">
                    <dl className="mobile-facts data-facts">
                      {[
                        ["系列标识", detailTicker],
                        ["系列类型", typeName(selected)],
                        [
                          "当前修订",
                          detail.active_revision_id || detail.revision_id,
                        ],
                        [
                          "固定版本",
                          detail.history_version_id ||
                            detail.revision?.history_version_id ||
                            (selected.ticker.startsWith("MWH:")
                              ? detail.id
                              : undefined),
                        ],
                      ]
                        .filter(([, value]) => value)
                        .map(([label, value]) => (
                          <div key={label}>
                            <dt>{label}</dt>
                            <dd>{value}</dd>
                          </div>
                        ))}
                    </dl>
                  </CollapsibleContent>
                </Collapsible>
                {(detail.dataset_id || selected.dataset_id) && (
                  <div className="data-related-actions">
                    {detail.dataset_id && (
                      <MobileButton
                        variant="outline"
                        disabled={!online || versionsLoading}
                        onClick={() => void loadVersions(detail.dataset_id)}
                      >
                        固定历史版本
                      </MobileButton>
                    )}
                    {selected.dataset_id && (
                      <MobileButton
                        variant="ghost"
                        disabled={!online}
                        onClick={() => void statuses("自建维护")}
                      >
                        查看维护状态
                      </MobileButton>
                    )}
                  </div>
                )}
                <p className="data-footnote">
                  目录存在不代表历史已完整获取。来源配置、历史维护与实时接续配置请在桌面完成。
                </p>
              </>
            )}
            <div className="mobile-sheet-actions watch-detail-actions data-detail-actions">
              <div className="watch-detail-buttons">
                <MobileButton
                  variant="outline"
                  disabled={
                    !online ||
                    busy ||
                    added ||
                    membership(selected).length > 0 ||
                    (selected.managed &&
                      (!detailTicker || !!detail?.cachedAt || !!detailError))
                  }
                  onClick={() => void add(selected)}
                >
                  {added || membership(selected).length
                    ? "已添加"
                    : busy
                      ? "正在添加…"
                      : "加入自选"}
                </MobileButton>
                <MobileButton
                  variant="default"
                  className="primary"
                  disabled={
                    busy ||
                    (selected.managed &&
                      (!online ||
                        !detailTicker ||
                        !!detail?.cachedAt ||
                        !!detailError))
                  }
                  onClick={() => void openRow(selected, true)}
                >
                  打开图表
                </MobileButton>
              </div>
            </div>
          </div>
        </MobileFullPage>
      )}
      <MobileSheet
        title="固定历史版本"
        open={versionsOpen}
        close={() => {
          versionsRequest.current?.abort();
          setVersionsOpen(false);
        }}
        onClosed={() => {
          setVersions(undefined);
          setVersionsLoading(false);
          setVersionsError("");
          const next = afterVersions.current;
          afterVersions.current = undefined;
          next?.();
        }}
      >
        <div className="data-panel">
          {versionsLoading && (
            <MobileLoading label="正在读取固定版本…" rows={2} />
          )}
          {versionsError &&
            panelError(
              versionsError,
              () => void loadVersions(detail?.dataset_id),
            )}
          {!versionsLoading &&
            !versionsError &&
            versions &&
            !versions.length && (
              <MobileEmpty title="暂无固定历史版本">
                发布后的可用版本将在这里显示。
              </MobileEmpty>
            )}
          {versions?.map((version) => (
            <Card className="data-status-card" key={version.id}>
              <CardHeader>
                <CardTitle>
                  版本 {version.id.slice(0, 8)}…{version.id.slice(-6)}
                </CardTitle>
                <CardDescription>
                  {dateTime(version.start)} — {dateTime(version.end)}
                </CardDescription>
              </CardHeader>
              <CardContent>
                <Badge variant="secondary">{statusLabel(version.status)}</Badge>
                <Collapsible className="data-version-identity">
                  <CollapsibleTrigger render={<MobileButton variant="ghost" />}>
                    完整版本标识
                    <ChevronRight aria-hidden="true" />
                  </CollapsibleTrigger>
                  <CollapsibleContent className="watch-collapse-panel">
                    <p>{version.id}</p>
                  </CollapsibleContent>
                </Collapsible>
                {version.payload_available === false && <p>版本数据暂不可用</p>}
              </CardContent>
              <CardFooter>
                <MobileButton
                  variant="outline"
                  disabled={
                    version.status !== "published" ||
                    version.payload_available === false
                  }
                  onClick={() => {
                    afterVersions.current = () =>
                      showChart("MWH:" + version.id);
                    setVersionsOpen(false);
                  }}
                >
                  打开此固定版本
                </MobileButton>
              </CardFooter>
            </Card>
          ))}
        </div>
      </MobileSheet>
      <MobileSheet
        title={support?.title || "任务与来源"}
        open={supportOpen}
        close={() => {
          supportRequest.current?.abort();
          setSupportOpen(false);
        }}
        onClosed={() => {
          setSupport(undefined);
          setSupportLoading(false);
          setSupportError("");
        }}
      >
        <div className="data-panel">
          <p className="data-footnote">
            {support?.title === "来源状态"
              ? "来源能力、目录同步与实时连接分别展示。目录已缓存不代表实时行情可用。"
              : "手机查看维护信息；创建、编辑、补齐与重构请在桌面完成。"}
          </p>
          {supportLoading && <MobileLoading label="正在读取状态…" rows={2} />}
          {supportError &&
            panelError(
              supportError,
              () => void statuses(support!.title, support!.page),
            )}
          {!supportLoading && !supportError && !support?.rows.length && (
            <MobileEmpty title="本页暂无记录">
              当前筛选下没有可展示的记录。
            </MobileEmpty>
          )}
          {support?.rows.map((row, index) => (
            <Card className="data-status-card" key={row.id || index}>
              <CardHeader>
                <CardTitle>
                  {row.display_symbol ||
                    row.logical_symbol ||
                    row.instrument_id ||
                    row.dataset_id ||
                    row.id ||
                    "状态记录"}
                </CardTitle>
                <CardDescription>
                  {[
                    row.category,
                    sources.find(
                      ([key]) => key === (row.identity?.source || row.source),
                    )?.[1] ||
                      row.source_display ||
                      row.identity?.source ||
                      row.source,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </CardDescription>
              </CardHeader>
              <CardContent>
                <Badge variant="secondary">
                  {statusLabel(
                    row.status ||
                      row.native_status ||
                      row.task_status ||
                      row.availability,
                  )}
                </Badge>
                {(row.timeframes || row.native_periods) && (
                  <p>
                    支持周期{" "}
                    {Array.isArray(row.timeframes || row.native_periods)
                      ? (row.timeframes || row.native_periods).join(" · ")
                      : "按来源能力"}
                  </p>
                )}
                {row.category === "目录同步" && (
                  <p>
                    {row.partition || row.scope || "目录"} · {row.count ?? 0} 项
                    {row.last_success
                      ? ` · 最近成功 ${dateTime(row.last_success)}`
                      : " · 暂无成功记录"}
                  </p>
                )}
                {row.category === "品种实时状态" && (
                  <p>
                    {row.observation_mode === "candle_close_sample"
                      ? "K 线采样"
                      : "实时报价"}
                    {(
                      row.observation_mode === "candle_close_sample"
                        ? row.sample_ready
                        : row.quote_ready
                    )
                      ? "已就绪"
                      : "未就绪"}
                    {" · 完成 K 线"}
                    {row.candle_ready ? "已就绪" : "未就绪"}
                  </p>
                )}
                {row.maintenance && (
                  <p>
                    维护
                    {row.maintenance.paused
                      ? "已暂停"
                      : row.maintenance.configured
                        ? "已配置"
                        : "未配置"}
                    {row.maintenance.last_success
                      ? ` · 最近成功 ${dateTime(row.maintenance.last_success)}`
                      : ""}
                  </p>
                )}
                {(row.reason || row.connection_error || row.error) && (
                  <p>{row.reason || row.connection_error || row.error}</p>
                )}
              </CardContent>
            </Card>
          ))}
          {support && support.title !== "来源状态" && (
            <nav
              className="mobile-inline-actions data-pagination"
              aria-label="状态分页"
            >
              <MobileButton
                variant="outline"
                disabled={supportLoading || support.page === 1}
                onClick={() => void statuses(support.title, support.page - 1)}
              >
                上一页
              </MobileButton>
              <span>第 {support.page} 页</span>
              <MobileButton
                variant="outline"
                disabled={
                  supportLoading ||
                  support.rows.length < 20 ||
                  (support.total != null && support.page * 20 >= support.total)
                }
                onClick={() => void statuses(support.title, support.page + 1)}
              >
                下一页
              </MobileButton>
            </nav>
          )}
        </div>
      </MobileSheet>
    </section>
  );
}
