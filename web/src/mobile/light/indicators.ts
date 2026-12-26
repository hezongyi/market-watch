import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import { api, errorMessage } from "../../api";
import { validIndicatorRead } from "../../advanced/indicatorRequests";
import {
  chartIndicatorReadBatch,
  chartIndicatorRows,
} from "mw-chart:indicator-coordinator";
import {
  barTime,
  checkPage,
  source,
  type Catalog,
  type Page,
  type Study,
  type Values,
} from "./model";

type Result = {
  name: string;
  params: Values;
  series: { key: string; values: { time: number; value: number | null }[] }[];
  presentation?: any;
  calculation?: any;
};
type ReadPage = Page & { indicators: Result[]; calculation_origin?: number };
type Part = { bars: Page["bars"]; result: Result };
type Read = { parts?: Part[]; error?: string; pending?: boolean };
type Table = Record<string, Read>;
const empty: Table = {};
const keyOf = (name: string, params: Values) =>
  JSON.stringify([
    name,
    Object.entries(params).sort(([a], [b]) => a.localeCompare(b)),
  ]);
export const studyKey = (study: Study) => keyOf(study.name, study.params);
export const knownProfiles = [
  "nr_breakout_v1",
  "supertrend_pine_v1",
  "rolling_range_squeeze_v1",
  "swing_sr_v1",
  "paio_v1",
];
export function useCatalog(visible: boolean) {
  const [value, set] = useState<Catalog>({}),
    [error, fail] = useState(""),
    [retry, again] = useState(0);
  useEffect(() => {
    if (!visible || Object.keys(value).length) return;
    const controller = new AbortController();
    fail("");
    void api<Catalog>("/advanced-charts/catalog", undefined, controller.signal)
      .then((result) => {
        if (!Object.keys(result).length) throw Error("暂无可用指标");
        if (!controller.signal.aborted) set(result);
      })
      .catch((e) => {
        if (!controller.signal.aborted) fail(errorMessage(e));
      });
    return () => controller.abort();
  }, [visible, retry]);
  return { value, error, retry: () => again((n) => n + 1) };
}
function demand(client: string, op: string, rows: unknown[]) {
  for (let i = 0; i < rows.length; i += 64)
    void api(
      "/charts/indicator-demands/" + op,
      {
        client,
        [op === "update" ? "leases" : "consumers"]: rows.slice(i, i + 64),
      },
      AbortSignal.timeout(10000),
    ).catch(() => {});
}

export function useStudies(
  symbol: string,
  frame: string,
  page: Page | undefined,
  studies: Study[],
  client: string,
  settled: MutableRefObject<Promise<void>>,
  reset: () => void,
) {
  const enabled = studies.filter((s) => !s.hidden);
  const specs = [
    ...new Map(
      enabled.map((s) => [studyKey(s), { name: s.name, params: s.params }]),
    ).values(),
  ];
  const signature = JSON.stringify(specs);
  const [data, set] = useState<{
    page?: Page;
    table: Table;
    signature: string;
  }>({ table: {}, signature: "" });
  const [retry, again] = useState(0);
  const recovering = useRef(0);
  // Keep the same consumer identity until its last visible instance leaves.
  // A new price snapshot advances generation, fencing late lease updates.
  type Slot = { id: string; generation: number; lease?: unknown; ready?: Read };
  const slots = useRef(new Map<string, Slot>());
  const snapshot = useRef<Page | undefined>(undefined);
  const epoch = useRef(0);
  const scope = JSON.stringify([client, symbol, frame]);
  useLayoutEffect(
    () => () => {
      demand(
        client,
        "release",
        Array.from(slots.current.values(), ({ id, generation }) => ({
          id,
          generation,
        })),
      );
      slots.current.clear();
      snapshot.current = undefined;
    },
    [scope],
  );
  useLayoutEffect(() => {
    const active = new Set(
      page ? specs.map((s) => keyOf(s.name, s.params)) : [],
    );
    const removed = [];
    for (const [key, slot] of slots.current) {
      if (active.has(key)) continue;
      removed.push({ id: slot.id, generation: slot.generation });
      slots.current.delete(key);
    }
    demand(client, "release", removed);
    const changed = snapshot.current !== page;
    snapshot.current = page;
    if (!page || !specs.length) {
      settled.current = Promise.resolve();
      return;
    }
    const controller = new AbortController(),
      signal = controller.signal;
    const current = () => !signal.aborted;
    const q = source(symbol, frame),
      combo = q.series_kind === "composite";
    const version = JSON.stringify([
      page.input_revision,
      page.revision_id,
      page.display_snapshot_id,
      page.provider_snapshot_id,
    ]);
    const read = chartIndicatorReadBatch(async (_s, _r, query) => {
      if (!validIndicatorRead(query.indicators))
        throw Error("指标参数超出范围");
      const response = await api<ReadPage>(
        "/charts/data",
        { ...q, ...query, client, published: q.series_kind !== "provider" },
        AbortSignal.any([signal, AbortSignal.timeout(30000)]),
      );
      checkPage(q, response, page);
      if (
        (page.display_snapshot_id &&
          response.display_snapshot_id !== page.display_snapshot_id) ||
        (page.provider_snapshot_id &&
          response.provider_snapshot_id !== page.provider_snapshot_id)
      )
        throw Error("指标快照已变更");
      return response;
    });
    const generation = ++epoch.current;
    const table: Table = {};
    const consumers = specs.flatMap((spec) => {
      const key = keyOf(spec.name, spec.params);
      const old = slots.current.get(key);
      if (!changed && old?.ready) {
        table[key] = old.ready;
        return [];
      }
      const id = old?.id ?? "light:" + crypto.randomUUID();
      slots.current.set(key, { id, generation });
      return [{ id, generation, spec }];
    });
    set({ page, signature, table: { ...table } });
    const renew = () =>
      demand(
        client,
        "update",
        Array.from(slots.current.values()).flatMap((slot) =>
          slot.lease ? [slot.lease] : [],
        ),
      );
    const renewal = setInterval(renew, 10000);
    const queue = new Map<string, () => void>();
    let poll: ReturnType<typeof setTimeout> | undefined;
    const timers = new Set<ReturnType<typeof setTimeout>>();
    function update(key: string, value: Read) {
      if (!current()) return;
      table[key] = value;
      const slot = slots.current.get(key);
      if (slot && value.parts) slot.ready = value;
      set({ page, signature, table: { ...table } });
    }
    async function run(
      consumer: (typeof consumers)[number],
      base: Page,
      attempt = 0,
    ) {
      const { spec } = consumer,
        key = keyOf(spec.name, spec.params);
      const parts: Part[] = [];
      let before = barTime(base.bars.at(-1)!) + 1;
      try {
        for (let i = 0; i < 100 && current(); i++) {
          const resultPage: ReadPage = await read(
            symbol,
            frame,
            {
              limit: Math.min(2000, base.bars.length + 1),
              before,
              indicators: [spec],
              _indicatorConsumer: consumer,
              provisional: true,
              ...(combo || q.series_kind === "history"
                ? { indicator_input_policy: "observed_display_v1" }
                : {}),
              ...(combo
                ? {
                    composite_revision_id: base.revision_id,
                    display_snapshot_id: base.display_snapshot_id,
                  }
                : {}),
              ...(q.series_kind === "provider"
                ? { provider_snapshot_id: base.provider_snapshot_id }
                : { dependency_before: base.bars[0].start }),
            },
            current,
            version,
          );
          if (!current()) return;
          const result = resultPage.indicators.find(
            (r) => keyOf(r.name, r.params) === key,
          );
          if (!result) throw Error("未收到指标结果");
          const progress = result.calculation;
          if (progress?.run_id && resultPage.bars.length) {
            slots.current.get(key)!.lease = {
              run_id: progress.run_id,
              snapshot_id: base.display_snapshot_id || null,
              start: resultPage.bars[0].start,
              end: resultPage.bars.at(-1)!.end,
              consumer,
            };
          }
          if (
            progress?.status === "failed" ||
            progress?.display_status === "failed"
          )
            throw Error("计算失败");
          if (
            progress &&
            ((progress.display_status &&
              progress.display_status !== "complete") ||
              (progress.status !== "complete" &&
                !progress.visible_complete &&
                progress.display_status !== "complete"))
          ) {
            if (attempt >= 12) throw Error("等待指标计算超时，请重试");
            update(key, { pending: true });
            queue.set(key, () => void run(consumer, base, attempt + 1));
            // Coalesce pending retries in one turn so chartIndicatorReadBatch can group them.
            poll ??= setTimeout(
              () => {
                poll = undefined;
                const batch = [...queue.values()];
                queue.clear();
                batch.forEach((start) => start());
              },
              Math.min(6000, 750 * 2 ** Math.min(4, attempt)),
            );
            return;
          }
          parts.unshift({ result, bars: resultPage.bars });
          const first = resultPage.bars[0];
          if (
            !first ||
            first.start <= base.bars[0].start ||
            resultPage.has_more === false
          )
            break;
          const next = resultPage.next_before ?? first.start;
          if (next >= before) throw Error("指标历史分页未推进");
          before = next;
        }
        update(key, { parts });
      } catch (e) {
        if (!current()) return;
        if (
          (e as { code?: string }).code === "DISPLAY_SNAPSHOT_EXPIRED" ||
          /快照已变更|行情版本已变化|批量指标输入/.test(errorMessage(e))
        ) {
          if (Date.now() - recovering.current > 15000) {
            recovering.current = Date.now();
            reset();
            return;
          }
        }
        if (!attempt && specs.length > 1) {
          // A bad parameter in one study must not poison unrelated studies on retry.
          const timer = setTimeout(
            () => {
              timers.delete(timer);
              void run(consumer, base, 1);
            },
            40 * consumers.indexOf(consumer),
          );
          timers.add(timer);
          return;
        }
        update(key, { error: errorMessage(e) });
      }
    }
    // Keep only the latest pending candle during rapid updates.
    const pace =
      changed && consumers.length
        ? new Promise<void>((resolve) => {
            const timer = setTimeout(resolve, 120);
            signal.addEventListener(
              "abort",
              () => {
                clearTimeout(timer);
                resolve();
              },
              { once: true },
            );
          })
        : Promise.resolve();
    settled.current = Promise.all([
      pace,
      ...consumers.map((c) => run(c, page)),
    ]).then(() => {
      if (current()) renew();
    });
    return () => {
      controller.abort();
      clearInterval(renewal);
      clearTimeout(poll);
      timers.forEach(clearTimeout);
    };
  }, [symbol, frame, page, signature, client, retry]);
  return {
    table:
      data.page === page && data.signature === signature ? data.table : empty,
    retry: () => again((n) => n + 1),
  };
}
export function projectStudy(study: Study, catalog: Catalog, read?: Read) {
  const meta = catalog[study.name];
  if (!meta || !read?.parts) return;
  const rows = new Map<
    number,
    ReturnType<typeof chartIndicatorRows>["rows"][number]
  >();
  let offsets: Record<string, number> = {};
  for (const { bars, result } of read.parts) {
    const projection = chartIndicatorRows(
      result,
      { bars },
      meta,
      study.params,
      study.inputs,
      barTime,
    );
    offsets = projection.offsets;
    for (const row of projection.rows) rows.set(row.time, row);
  }
  return {
    study,
    meta,
    rows: [...rows.values()].sort((a, b) => a.time - b.time),
    offsets,
    presentation: read.parts.at(-1)?.result.presentation,
  };
}
export type Projection = NonNullable<ReturnType<typeof projectStudy>>;
