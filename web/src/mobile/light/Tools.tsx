import { useState } from "react";
import {
  ChevronRight,
  Eye,
  EyeOff,
  Plus,
  Star,
  Trash2,
  Settings2,
  Maximize2,
  Minimize2,
  ArrowLeft,
} from "lucide-react";
import { indicatorMatches } from "mw-chart:indicator-picker";
import { errorMessage } from "../../api";
import type { Profile } from "../cache";
import { useSymbolSearch } from "../useSymbolSearch";
import { SymbolSearchPanel, SymbolSearchRow } from "../SymbolSearch";
import {
  SymbolSearchFilterButton,
  SymbolSearchFilters,
  useSymbolSearchFilters,
} from "../SymbolSearchFilters";
import SymbolIdentityRow from "../SymbolIdentityRow";
import { actionableRow, rowKey } from "../dataMarkets";
import { watchSymbolPage } from "../watchSymbolSearch";
import { Button } from "../components/ui/button";
import { Switch } from "../components/ui/switch";
import { Input } from "../components/ui/input";
import MobileSelect from "../MobileSelect";
import MobileSheet from "../MobileSheet";
import {
  createStudy,
  displayFields,
  type Catalog,
  type Layout,
  type Study,
  type Definition,
  type InputRule,
  type Values,
} from "./model";
import { knownProfiles } from "./indicators";

export function Search({
  profile,
  online,
  pick,
  close,
}: {
  profile: Profile;
  online: boolean;
  pick: (v: string) => void;
  close: () => void;
}) {
  const filters = useSymbolSearchFilters();
  const [query, set] = useState(""),
    [issue, fail] = useState(""),
    [busy, wait] = useState(false);
  const result = useSymbolSearch({
    profile,
    online,
    active: true,
    queryKey: JSON.stringify(["chart", query, filters.value]),
    identity: rowKey,
    fetchPage: (cursor, signal) =>
      watchSymbolPage(query, cursor, signal, [], filters.value, true),
  });
  return (
    <MobileSheet
      title="切换品种"
      fullHeight
      close={close}
      dismissible={!busy}
      headerActions={<SymbolSearchFilterButton state={filters} />}
    >
      <SymbolSearchPanel
        query={query}
        onQuery={set}
        label="搜索图表品种"
        active
        online={online}
        loading={result.loading}
        loaded={result.loaded}
        error={result.error}
        retry={result.retry}
        loadNext={result.loadNext}
        hasNext={!!result.next}
        enhancedFilters={<SymbolSearchFilters state={filters} />}
      >
        {issue && <p role="alert">{issue}</p>}
        {result.loaded && !result.items.length && <p>未找到匹配品种</p>}
        {result.items.map((row) => (
          <SymbolSearchRow
            key={rowKey(row)}
            disabled={busy || !online}
            onSelect={() => {
              wait(true);
              void actionableRow(row)
                .then((value) => pick(value.ticker))
                .catch((e) => fail(errorMessage(e)))
                .finally(() => wait(false));
            }}
          >
            <SymbolIdentityRow
              row={row}
              code={row.display_symbol || row.symbol || row.ticker}
              name={row.instrument_name || row.description}
              custom={!!row.managed}
            />
          </SymbolSearchRow>
        ))}
      </SymbolSearchPanel>
    </MobileSheet>
  );
}
export function Periods({
  layout,
  frames,
  frame,
  change,
  select,
}: {
  layout: Layout;
  frames: string[];
  frame: string;
  change: (v: Layout) => void;
  select: (v: string) => void;
}) {
  return (
    <div className="lc-grid">
      {frames.map((f) => (
        <div key={f} className="lc-period" data-current={f === frame}>
          <Button variant="plain" onClick={() => select(f)}>
            {f}
          </Button>
          <Button
            aria-label={"收藏 " + f}
            variant="plain"
            aria-pressed={layout.favorites.includes(f)}
            onClick={() =>
              change({
                ...layout,
                favorites: layout.favorites.includes(f)
                  ? layout.favorites.filter((x) => x !== f)
                  : [...layout.favorites, f],
              })
            }
          >
            <Star
              fill={layout.favorites.includes(f) ? "currentColor" : "none"}
            />
          </Button>
        </div>
      ))}
    </div>
  );
}
function Field({
  rule,
  value,
  set,
}: {
  rule: InputRule;
  value: Values[string];
  set: (v: Values[string]) => void;
}) {
  const label = rule.label || rule.name || rule.id;
  return (
    <div className="lc-row">
      <span>{label}</span>
      {rule.type === "bool" ? (
        <Switch aria-label={label} checked={!!value} onCheckedChange={set} />
      ) : rule.options?.length ? (
        <MobileSelect
          label={label}
          value={String(value)}
          onChange={set}
          items={rule.options.map((v) => ({ label: v, value: v }))}
        />
      ) : (
        <Input
          aria-label={label}
          value={String(value ?? "")}
          inputMode={
            ["integer", "float"].includes(rule.type) ? "decimal" : "text"
          }
          maxLength={rule.max_length}
          onChange={(e) => set(e.target.value)}
        />
      )}
    </div>
  );
}
function Edit({
  initial,
  meta,
  save,
  cancel,
}: {
  initial: Study;
  meta: Definition;
  save: (s: Study) => void;
  cancel: () => void;
}) {
  const [s, update] = useState(initial),
    [error, fail] = useState("");
  const fields: { rule: InputRule; key: "params" | "inputs" }[] = [
    ...Object.entries(meta.parameter_schema || {}).map(([id, rule]) => ({
      rule: { ...rule, id },
      key: "params" as const,
    })),
    ...displayFields(meta).map((rule) => ({ rule, key: "inputs" as const })),
  ];
  const groups = new Map<string, typeof fields>();
  for (const f of fields) {
    const group = f.rule.group || (f.key === "params" ? "计算参数" : "显示");
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group)!.push(f);
  }
  function commit() {
    const next = structuredClone(s);
    for (const { key, rule } of fields) {
      const v = next[key][rule.id];
      if (["integer", "float"].includes(rule.type)) {
        const n = Number(v);
        if (
          !String(v).trim() ||
          !Number.isFinite(n) ||
          (rule.type === "integer" && !Number.isInteger(n)) ||
          n < (rule.min ?? -Infinity) ||
          n > (rule.max ?? Infinity)
        )
          return fail((rule.label || rule.id) + " 超出有效范围");
        next[key][rule.id] = n;
      }
      if (rule.type === "color" && !CSS.supports("color", String(v)))
        return fail("请检查颜色值");
    }
    save(next);
  }
  return (
    <div className="lc-list">
      <Button variant="ghost" onClick={cancel}>
        <ArrowLeft />
        {meta.label}
      </Button>
      {[...groups].map(([name, items], i) => (
        <details key={name} open={i === 0}>
          <summary>{name}</summary>
          {items.map(({ rule, key }) => (
            <Field
              key={key + rule.id}
              rule={rule}
              value={s[key][rule.id] ?? rule.default}
              set={(v) => update({ ...s, [key]: { ...s[key], [rule.id]: v } })}
            />
          ))}
        </details>
      ))}
      {error && <p role="alert">{error}</p>}
      <div className="lc-footer">
        <Button
          variant="outline"
          onClick={() => update({ ...createStudy(s.name, meta), id: s.id })}
        >
          恢复默认
        </Button>
        <Button onClick={commit}>应用</Button>
      </div>
    </div>
  );
}
export function Studies({
  modifying,
  layout,
  catalog,
  change,
  focus,
  enlarge,
  fallback,
  amountLabel,
  available,
}: {
  modifying: (v: boolean) => void;
  layout: Layout;
  catalog: Catalog;
  change: (v: Layout, close?: boolean) => void;
  focus?: string;
  enlarge: (id?: string) => void;
  fallback: () => void;
  amountLabel: string;
  available: boolean;
}) {
  const [query, search] = useState(""),
    [edit, setEdit] = useState<Study>();
  const list = indicatorMatches(
    Object.entries(catalog).map(([name, d]) => ({
      id: name,
      name,
      label: d.label,
      aliases: d.aliases || [],
    })),
    query,
  );
  function replace(s: Study, close = false) {
    change(
      {
        ...layout,
        studies: layout.studies.some((v) => v.id === s.id)
          ? layout.studies.map((v) => (v.id === s.id ? s : v))
          : [...layout.studies, s],
      },
      close,
    );
  }
  function configure(s?: Study) {
    setEdit(s);
    modifying(!!s);
  }
  if (edit && catalog[edit.name])
    return (
      <Edit
        initial={edit}
        meta={catalog[edit.name]}
        cancel={() => configure()}
        save={(s) => replace(s, true)}
      />
    );
  return (
    <div className="lc-list">
      <Input
        type="search"
        placeholder="搜索指标名称或代码"
        value={query}
        onChange={(e) => search(e.target.value)}
      />
      {!query && (
        <>
          <div className="lc-row">
            <span>
              {amountLabel}
              {available ? "" : " · 暂无来源量"}
            </span>
            <Switch
              aria-label={amountLabel}
              disabled={!available && !layout.volume}
              checked={layout.volume}
              onCheckedChange={(volume) => change({ ...layout, volume })}
            />
          </div>
          {layout.studies.map((s) => (
            <div className="lc-row" key={s.id}>
              <button
                className="lc-grow"
                onClick={() =>
                  catalog[s.name]
                    ? configure(
                        s.version && s.version !== catalog[s.name].version
                          ? {
                              ...createStudy(s.name, catalog[s.name]),
                              id: s.id,
                            }
                          : s,
                      )
                    : fallback()
                }
              >
                {s.name}
                {s.version && s.version !== catalog[s.name]?.version
                  ? " · 请核对新版参数"
                  : ""}
                <small>{Object.values(s.params).slice(0, 3).join(" · ")}</small>
              </button>
              {catalog[s.name]?.pane === "sub" && (
                <>
                  <button
                    aria-label="折叠副图"
                    onClick={() => replace({ ...s, collapsed: !s.collapsed })}
                  >
                    <ChevronRight
                      style={{
                        transform: s.collapsed ? "none" : "rotate(90deg)",
                      }}
                    />
                  </button>
                  <button
                    aria-label="放大副图"
                    onClick={() => enlarge(focus === s.id ? undefined : s.id)}
                  >
                    {focus === s.id ? <Minimize2 /> : <Maximize2 />}
                  </button>
                </>
              )}
              <button
                aria-label="显隐指标"
                onClick={() => replace({ ...s, hidden: !s.hidden })}
              >
                {s.hidden ? <EyeOff /> : <Eye />}
              </button>
              <button
                aria-label="删除指标"
                onClick={() =>
                  change({
                    ...layout,
                    studies: layout.studies.filter((v) => v.id !== s.id),
                  })
                }
              >
                <Trash2 />
              </button>
            </div>
          ))}
        </>
      )}
      <h3>添加指标</h3>
      {list.map(({ name, label }) => {
        const meta = catalog[name],
          unsupported =
            meta.render_profile && !knownProfiles.includes(meta.render_profile);
        return (
          <div key={name} className="lc-row">
            <button
              className="lc-grow"
              aria-label={"添加 " + name}
              onClick={() =>
                unsupported
                  ? fallback()
                  : replace(createStudy(name, meta), true)
              }
            >
              <b>{label}</b>
              <small>
                {name} ·{" "}
                {unsupported
                  ? "用专业图打开"
                  : meta.pane === "main"
                    ? "主图"
                    : "副图"}
              </small>
            </button>
            {!unsupported && (
              <button
                aria-label={"设置 " + name}
                onClick={() => configure(createStudy(name, meta))}
              >
                <Settings2 />
              </button>
            )}
            <button
              aria-label={"快速添加 " + name}
              onClick={() =>
                unsupported
                  ? fallback()
                  : replace(createStudy(name, meta), true)
              }
            >
              {unsupported ? <ChevronRight /> : <Plus />}
            </button>
          </div>
        );
      })}
    </div>
  );
}
