import { useState, useEffect, useRef, type PointerEvent } from "react";
import {
  ArrowUp,
  ArrowDown,
  GripVertical,
  Bell,
  Ellipsis,
  FolderInput,
  Trash2,
  Pencil,
  Plus,
  ChevronDown,
  Check,
} from "lucide-react";
import { api } from "../api";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  TabsPanels,
} from "./components/ui/tabs";
import { Button } from "./components/ui/button";
import { Input } from "./components/ui/input";
import { HeaderIconButton } from "./components/HeaderIconButton";
import { MobileFullPage, WatchConfirm } from "./WatchOverlays";
import MobileSheet from "./MobileSheet";
import {
  allSymbols,
  transferSymbols,
  removeGroup,
  type WatchList,
} from "./watchlists";

type Label = (id: string) => {
  alert?: boolean;
  code: string;
  source: string;
  ready: boolean;
};
type Action = { ids: string[]; move: boolean };
export function Transfer({
  action,
  lists,
  scope,
  label,
  close,
  apply,
  busy,
  error,
}: {
  action: Action;
  lists: WatchList[];
  scope: string;
  label: Label;
  close(): void;
  apply: (lists: WatchList[]) => void;
  busy: boolean;
  error?: string;
}) {
  const [target, setTarget] = useState("");
  const from = lists.find((g) => g.id === scope)?.title || "所有分组";
  const to = lists.find((g) => g.id === target);
  const first = label(action.ids[0]);
  const subject =
    action.ids.length === 1
      ? first.code + " · " + first.source
      : action.ids.length + " 个品种";
  if (action.move && !to)
    return (
      <MobileSheet
        title="移动分组"
        description={subject + " · 来自" + from}
        close={close}
      >
        <div className="wa-card">
          {lists.map((g) => (
            <Button
              variant="plain"
              key={g.id}
              disabled={g.id === scope}
              onClick={() => setTarget(g.id)}
            >
              {g.title}
            </Button>
          ))}
        </div>
      </MobileSheet>
    );
  return (
    <WatchConfirm
      title={to ? "确认移动分组？" : "确认移除自选？"}
      description={[
        subject,
        to
          ? "从" + from + "移至" + to.title
          : "从" + from + "移除，已有告警将保留",
        error,
      ]
        .filter(Boolean)
        .join(" · ")}
      destructive={!to}
      actionLabel={busy ? "保存中…" : to ? "移动" : "移除"}
      onClose={() => {
        close();
      }}
      onAccept={() => {
        if (busy) close();
        else apply(transferSymbols(lists, scope, action.ids, to?.id));
      }}
    />
  );
}
function Grip({
  name,
  index,
  move,
  menu,
  disabled,
}: {
  name: string;
  index: number;
  move: (from: number, to: number) => void;
  menu: () => void;
  disabled: boolean;
}) {
  const drag = useRef<{
    start: number;
    y: number;
    to: number;
    active: boolean;
    frame: number;
  } | null>(null);
  const stop = () => {
    const d = drag.current;
    if (d) cancelAnimationFrame(d.frame);
    drag.current = null;
  };
  useEffect(() => stop, []);
  const begin = (e: PointerEvent<HTMLButtonElement>) => {
    if (!e.isPrimary || e.button !== 0) return;
    const el = e.currentTarget,
      line = el.closest<HTMLElement>(".wa-line")!,
      box = line.closest<HTMLElement>(".mobile-drawer-scroll")!;
    el.setPointerCapture(e.pointerId);
    const d = (drag.current = {
      start: e.clientY,
      y: e.clientY,
      to: index,
      active: false,
      frame: 0,
    });
    const tick = () => {
      if (d.active) {
        const rect = box.getBoundingClientRect();
        box.scrollTop +=
          d.y < rect.top + 50 ? -10 : d.y > rect.bottom - 50 ? 10 : 0;
        const rows = Array.from(line.parentElement!.children) as HTMLElement[];
        const next = rows.findIndex((row) => {
          const b = row.getBoundingClientRect();
          return d.y < b.top + b.height / 2;
        });
        d.to =
          next < 0
            ? rows.length - 1
            : Math.max(0, next - (next > index ? 1 : 0));
        for (const [i, row] of rows.entries())
          row.toggleAttribute("data-drop", i === d.to);
      }
      d.frame = requestAnimationFrame(tick);
    };
    tick();
  };
  function finish(e: PointerEvent<HTMLButtonElement>) {
    const d = drag.current;
    stop();
    e.currentTarget
      .closest(".wa-card")
      ?.querySelectorAll("[data-drop]")
      .forEach((el) => el.removeAttribute("data-drop"));
    if (e.type === "pointerup" && d?.active) move(index, d.to);
  }
  const moved = useRef(false);
  return (
    <Button
      variant="plain"
      size="icon"
      aria-label={"调整顺序 " + name}
      disabled={disabled}
      data-no-tab-swipe=""
      style={{ touchAction: "none" }}
      onPointerDown={(e) => {
        moved.current = false;
        begin(e);
      }}
      onPointerMove={(e) => {
        const d = drag.current;
        if (d) {
          d.y = e.clientY;
          if (Math.abs(d.y - d.start) > 6) d.active = moved.current = true;
        }
      }}
      onPointerCancel={finish}
      onLostPointerCapture={finish}
      onPointerUp={finish}
      onClick={(e) => {
        if (!moved.current || !e.detail) menu();
      }}
    >
      <GripVertical />
    </Button>
  );
}
export default function WatchManage({
  initial,
  group,
  label,
  online,
  busy,
  error,
  save,
  close,
  reload,
}: {
  initial: WatchList[];
  group: string;
  label: Label;
  online: boolean;
  busy: boolean;
  error: string;
  save: (lists: WatchList[]) => Promise<unknown>;
  close: () => void;
  reload: () => void;
}) {
  const [lists, set] = useState(initial),
    [groups, tab] = useState(false),
    [scope, select] = useState(group || initial[0]?.id || "");
  const [multi, batch] = useState(false),
    [picked, pick] = useState<string[]>([]),
    [menu, show] = useState(""),
    [action, act] = useState<Action>(),
    [edit, form] = useState<string>(),
    [name, type] = useState(""),
    [remove, del] = useState(""),
    [confirm, ask] = useState(false);
  const [references, refs] = useState<string[]>();
  useEffect(() => {
    if (online)
      void api<{ group_ids: string[] }>("/briefings/plan")
        .then((row) => refs(row.group_ids))
        .catch(() => {});
  }, [online]);
  const current = lists.find((g) => g.id === scope),
    items = current?.symbols || allSymbols({ lists });
  const ids = groups ? lists.map((g) => g.id) : items;
  const locked = busy || !online,
    dirty = JSON.stringify(initial) !== JSON.stringify(lists);
  const movable = groups || !!current;
  const exit = () => {
    batch(false);
    pick([]);
    show("");
  };
  const entry = lists.find((g) => g.id === menu);
  const index = ids.indexOf(menu);
  const title = name.trim();
  const invalid =
    !title ||
    Array.from(title).length > 20 ||
    ["全部", "全部自选"].includes(title) ||
    lists.some((g) => g.id !== edit && g.title.trim() === title);
  const ready = items.filter((id) => label(id).ready);
  function reorder(from: number, to: number) {
    if (!movable || locked || from === to || to < 0 || to >= ids.length) return;
    const order = [...ids];
    order.splice(to, 0, ...order.splice(from, 1));
    set(
      groups
        ? order.map((id) => lists.find((g) => g.id === id)!)
        : lists.map((g) => (g === current ? { ...g, symbols: order } : g)),
    );
  }
  function start(id = "") {
    form(id);
    type(lists.find((g) => g.id === id)?.title || "");
    show("");
  }
  const actions = (selected: string[]) => (
    <>
      <Button
        variant="plain"
        disabled={locked || lists.length < 2 || !selected.length}
        onClick={() => {
          act({ ids: selected, move: true });
          show("");
        }}
      >
        <FolderInput />
        移动分组
      </Button>
      <Button
        variant="plain"
        className="wa-danger"
        disabled={locked || !selected.length}
        onClick={() => {
          act({ ids: selected, move: false });
          show("");
        }}
      >
        <Trash2 />
        移除
      </Button>
    </>
  );
  return (
    <MobileFullPage
      open
      title="管理自选"
      dirty={dirty}
      dismissible={!busy}
      onBack={multi ? exit : undefined}
      close={close}
      headerActions={
        <Button
          variant="plain"
          disabled={busy || (dirty && !online)}
          onClick={() => {
            if (!dirty) close();
            else
              void save(lists).then((ok) => {
                if (ok) close();
              });
          }}
        >
          {busy ? "保存中…" : dirty ? "保存" : "完成"}
        </Button>
      }
    >
      <Tabs
        className="watch-manage-tabs"
        swipe
        value={groups ? "groups" : "symbols"}
        onValueChange={(v) => {
          tab(v === "groups");
          exit();
        }}
      >
        <TabsList className="wa-segments" aria-label="管理内容">
          <TabsTrigger value="symbols" aria-label="品种">
            品种 {items.length}
          </TabsTrigger>
          <TabsTrigger value="groups" aria-label="分组">
            分组 {lists.length}
          </TabsTrigger>
        </TabsList>
        <TabsPanels>
          {[false, true].map((isGroup) => {
            const ids = isGroup ? lists.map((g) => g.id) : items;
            const selecting = multi && !isGroup;
            return (
              <TabsContent
                value={isGroup ? "groups" : "symbols"}
                key={String(isGroup)}
              >
                <div className="wa-tools">
                  <div className="wa-flex">
                    {isGroup ? (
                      <Button
                        variant="plain"
                        disabled={locked}
                        onClick={() => start()}
                      >
                        <Plus />
                        新建分组
                      </Button>
                    ) : (
                      <>
                        <Button variant="plain" onClick={() => show("@scope")}>
                          {current?.title || "全部"}
                          <ChevronDown />
                        </Button>
                        <Button
                          variant="plain"
                          onClick={() => {
                            pick([]);
                            batch(!selecting);
                          }}
                          disabled={locked || !items.length}
                        >
                          {selecting ? "取消" : "多选"}
                        </Button>
                      </>
                    )}
                  </div>
                  {!online && <p>离线 · 仅可查看</p>}
                  {error && (
                    <div role="status">
                      尚未保存 · {error}
                      <Button
                        variant="plain"
                        disabled={busy}
                        onClick={() => ask(true)}
                      >
                        重新加载
                      </Button>
                    </div>
                  )}
                  {selecting && (
                    <div className="wa-flex">
                      <Button
                        variant="plain"
                        onClick={() =>
                          pick(picked.length === ready.length ? [] : ready)
                        }
                      >
                        {picked.length === ready.length ? "清空" : "全选"}{" "}
                        {picked.length}
                      </Button>
                      {actions(picked)}
                    </div>
                  )}
                </div>
                {!isGroup && !current && <p>进入具体分组可调整顺序</p>}
                {!ids.length ? (
                  <p>暂无{isGroup ? "分组" : "品种"}</p>
                ) : (
                  <div className="wa-card">
                    {ids.map((id, i) => {
                      const g = isGroup ? lists[i] : null;
                      const info = g
                        ? {
                            code: g.title,
                            source: g.symbols.length + " 个品种",
                            ready: true,
                          }
                        : label(id);
                      const toggle = () =>
                        pick(
                          picked.includes(id)
                            ? picked.filter((x) => x !== id)
                            : [...picked, id],
                        );
                      return (
                        <div className="wa-line" key={id}>
                          {!selecting && (isGroup || !!current) && (
                            <Grip
                              name={info.code}
                              index={i}
                              disabled={locked || !info.ready}
                              menu={() => show(id)}
                              move={reorder}
                            />
                          )}
                          <Button
                            variant="plain"
                            className="wa-name"
                            disabled={busy || !info.ready}
                            aria-pressed={
                              selecting ? picked.includes(id) : undefined
                            }
                            onClick={() => {
                              if (selecting) toggle();
                              else if (g) {
                                select(id);
                                tab(false);
                              } else show(id);
                            }}
                          >
                            {selecting && (
                              <span className="wa-box">
                                {picked.includes(id) && <Check />}
                              </span>
                            )}
                            <span>
                              {info.code}
                              {!g && label(id).alert && (
                                <Bell aria-label="已有告警" />
                              )}
                              <small>{info.source}</small>
                            </span>
                          </Button>
                          {!selecting && (
                            <HeaderIconButton
                              icon={Ellipsis}
                              label={"更多 " + info.code}
                              disabled={busy || !info.ready}
                              onClick={() => show(id)}
                            />
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </TabsContent>
            );
          })}
        </TabsPanels>
      </Tabs>
      {menu === "@scope" ? (
        <MobileSheet title="管理范围" close={() => show("")}>
          <div className="wa-card">
            {[{ id: "", title: "全部" }, ...lists].map((g) => (
              <Button
                variant="plain"
                key={g.id}
                aria-pressed={scope === g.id}
                onClick={() => {
                  select(g.id);
                  exit();
                }}
              >
                {g.title}
              </Button>
            ))}
          </div>
        </MobileSheet>
      ) : (
        index >= 0 && (
          <MobileSheet
            title={entry?.title || label(menu).code}
            close={() => show("")}
          >
            <div className="wa-card">
              {movable &&
                [-1, 1].map((n) => (
                  <Button
                    key={n}
                    variant="plain"
                    disabled={locked || !ids[index + n]}
                    onClick={() => {
                      reorder(index, index + n);
                      show("");
                    }}
                  >
                    {n < 0 ? <ArrowUp /> : <ArrowDown />}
                    {n < 0 ? "上移" : "下移"}
                  </Button>
                ))}
              {entry ? (
                <>
                  <Button
                    variant="plain"
                    disabled={locked}
                    onClick={() => start(menu)}
                  >
                    <Pencil />
                    重命名
                  </Button>
                  <Button
                    className="wa-danger"
                    variant="plain"
                    disabled={locked}
                    onClick={() => {
                      del(menu);
                      show("");
                    }}
                  >
                    <Trash2 />
                    删除分组
                  </Button>
                </>
              ) : (
                actions([menu])
              )}
            </div>
          </MobileSheet>
        )
      )}
      {edit !== undefined && (
        <MobileSheet
          title={edit ? "重命名分组" : "新建分组"}
          dirty={name !== (lists.find((g) => g.id === edit)?.title || "")}
          close={() => form(undefined)}
        >
          <Input
            autoFocus
            aria-label="分组名称"
            value={name}
            onChange={(e) => type(e.target.value)}
          />
          <p>
            {invalid
              ? "请输入 1–20 字，不可重复或使用全部、全部自选"
              : "名称可用"}
          </p>
          <Button
            disabled={locked || invalid}
            onClick={() => {
              set(
                edit
                  ? lists.map((g) => (g.id === edit ? { ...g, title } : g))
                  : [...lists, { id: crypto.randomUUID(), title, symbols: [] }],
              );
              form(undefined);
            }}
          >
            保存分组
          </Button>
        </MobileSheet>
      )}
      {remove && (
        <WatchConfirm
          title="删除分组？"
          description={
            lists.find((g) => g.id === remove)?.title +
            (lists.find((g) => g.id === remove)?.title === "未分组" &&
            lists
              .find((g) => g.id === remove)
              ?.symbols.some(
                (id) =>
                  !lists.some((g) => g.id !== remove && g.symbols.includes(id)),
              )
              ? " · 仍有仅属于本组的品种，删除后会重建未分组并保留这些品种。"
              : " · 无其他归属的品种将保留至未分组。") +
            (!references
              ? "晨报引用未能核对。"
              : references.includes(remove)
                ? "晨报正在使用该组，删除会影响晨报。"
                : "")
          }
          destructive
          actionLabel="删除"
          onClose={() => del("")}
          onAccept={() => {
            set(removeGroup({ lists }, remove));
            if (scope === remove) select("");
            del("");
          }}
        />
      )}
      {action && (
        <Transfer
          action={action}
          lists={lists}
          scope={scope}
          label={label}
          busy={locked}
          close={() => act(undefined)}
          apply={(next) => {
            set(next);
            act(undefined);
            exit();
          }}
        />
      )}
      {confirm && (
        <WatchConfirm
          title="放弃草稿并重新加载？"
          description="将读取最新分组。"
          actionLabel="重新加载"
          onClose={() => ask(false)}
          onAccept={reload}
        />
      )}
    </MobileFullPage>
  );
}
