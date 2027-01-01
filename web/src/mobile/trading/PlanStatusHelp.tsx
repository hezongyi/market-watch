import { useTradingEnvironment } from "./environment";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../components/ui/collapsible";
import { useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CircleHelp,
  CirclePause,
  Clock3,
  FilePenLine,
  ListChecks,
  LoaderCircle,
  ShieldCheck,
} from "lucide-react";
import { MobileFullPage } from "../WatchOverlays";
import MobileSheet from "../MobileSheet";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Button } from "../components/ui/button";
import { displayTime } from "../displayTime";
import { withdrawalLabel, historyKey, ruleDefinitions, statuses, type StatusKey } from "./planStatus";
import { draftDeadline, planPresentation, versionNote } from "./planPresentation";
import type { Account, Plan } from "./trading";
import type { PlanHistory } from "./PlanHistoryPanel";
import "./plan-status.css";

const icons = {
  unknown: CircleAlert,
  review: CircleAlert,
  blocked: CircleAlert,
  draft: FilePenLine,
  protect: ShieldCheck,
  paused: CirclePause,
  ended: CircleCheck,
  waiting: Clock3,
};

export function StatusMark({ code }: { code: StatusKey }) {
  const [, tone, label] = statuses[code];
  const Icon = code === "pending" ? ListChecks : code === "queued" || code === "receipt" ? LoaderCircle : icons[tone];
  return (
    <span className="plan-status" data-tone={tone}>
      <Icon aria-hidden="true" />
      {label}
    </span>
  );
}

const sections = [
  ["watch", "正在值守"],
  ["attention", "需要处理"],
  ["ended", "已结束"],
] as const;
const keys = Object.keys(statuses) as StatusKey[];

function Glossary({ account, focus }: { account?: Account; focus?: StatusKey }) {
  const target = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!focus) return;
    const frame = requestAnimationFrame(() => target.current?.scrollIntoView({ block: "center" }));
    return () => cancelAnimationFrame(frame);
  }, [focus]);
  const counts = new Map<StatusKey, number>();
  const page = account?.page;
  const complete =
    page?.snapshot &&
    page.counts &&
    account?.plans.length === page.plans_total &&
    account.plans.every((p) => p.workflow && Object.hasOwn(page.counts!, p.workflow.group)) &&
    new Set(account.plans.map((p) => p.id)).size === page.plans_total &&
    !Object.values(page.group_cursors ?? {}).some(Boolean);
  for (const p of account?.plans ?? []) {
    const key = planPresentation(p).key;
    if (key) counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return (
    <div className="oms-glossary">
      <div className="oms-flow">
        <strong>等待入场 → 已挂单 → 管理持仓 → 已平仓</strong>
        <p>市价入场可跳过挂单。接管已有持仓可直接开始管理。只配置入场时，成交后可能还要安排管理。</p>
      </div>
      {sections.map(([group, title]) => (
        <Collapsible key={group} defaultOpen={group === (focus ? statuses[focus][0] : "watch")}>
          <CollapsibleTrigger>
            {title}
            <ChevronDown aria-hidden="true" />
          </CollapsibleTrigger>
          <CollapsibleContent>
            {keys
              .filter((k) => statuses[k][0] === group)
              .sort((a, b) => Number(counts.has(b)) - Number(counts.has(a)))
              .map((k) => (
                <article key={k} ref={focus === k ? target : undefined} aria-current={focus === k || undefined}>
                  <StatusMark code={k} />
                  {complete && counts.has(k) && <small>当前账户 {counts.get(k)} 项</small>}
                  <p>{statuses[k][3]}</p>
                  <p>{statuses[k][4]}</p>
                </article>
              ))}
          </CollapsibleContent>
        </Collapsible>
      ))}
      <Collapsible>
        <CollapsibleTrigger>
          规则执行状态
          <ChevronDown aria-hidden="true" />
        </CollapsibleTrigger>
        <CollapsibleContent>
          {Object.values(ruleDefinitions).map(([label, text]) => (
            <article key={label}>
              <strong>{label}</strong>
              <p>{text}</p>
            </article>
          ))}
        </CollapsibleContent>
      </Collapsible>
      <p>归档后在历史中查看。作废的计划默认隐藏，仍保留原交易结果。</p>
    </div>
  );
}

export function PlanHelpButton({ account }: { account?: Account }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <>
      <HeaderIconButton
        ref={trigger}
        icon={CircleHelp}
        label="计划状态说明"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      />
      <MobileFullPage
        open={open}
        title="计划状态说明"
        close={() => setOpen(false)}
        onClosed={() => trigger.current?.focus({ preventScroll: true })}
      >
        {open && <Glossary account={account} />}
      </MobileFullPage>
    </>
  );
}

export function useStatusExplanation({ plan, replay, cached }: { plan: Plan; replay?: PlanHistory; cached?: boolean }) {
  const { now: businessNow } = useTradingEnvironment();
  const [open, setOpen] = useState(false);
  const [focus, setFocus] = useState<StatusKey>();
  const pending = useRef<StatusKey | undefined>(undefined);
  const trigger = useRef<HTMLButtonElement>(null);
  const view = planPresentation(plan);
  const w = plan.workflow;
  const key = (view.group === "ended" && replay && historyKey(replay)) || view.key;
  const [, , label, meaning, action] = statuses[key];
  const ended = statuses[key][0] === "ended";
  const revision = !ended && versionNote(plan);
  const stale = cached || w?.freshness === "stale";
  const restore = () => trigger.current?.focus({ preventScroll: true });
  const holding = w && w.positions > 0;
  const readOnly = w?.controls_enabled === false;
  const primary = w?.actions?.find((a) => a.action === w.primary_action);
  const expiredChange = revision && (plan.spec.entry_deadline ?? draftDeadline(plan)) <= businessNow();
  const advice =
    key === "unknown" || key === "positionConflict" || key === "reconcile"
      ? action
      : readOnly && !ended
        ? "查看计划详情和券商记录。"
        : primary && !primary.available && primary.resolution === "reconcile"
          ? "请先核对现有订单与指令回执。"
          : primary && !primary.available && primary.reason === "account_disabled"
            ? "请先检查账户交易权限。"
            : expiredChange
              ? "修改稿已过期，请调整期限后重新审阅。"
              : revision && key === "managed"
                ? "请审阅待批准的修改。"
                : action;
  const cancellation = key === "withdrawn" && withdrawalLabel(replay?.withdrawal_reason ?? w?.withdrawal_reason);
  const blocked = primary && !primary.available && primary.reason === "account_disabled";
  return {
    trigger: (
      <Button
        ref={trigger}
        variant="plain"
        className="oms-status-trigger"
        aria-label={"状态说明：" + label}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <StatusMark code={key} />
        <CircleHelp size={16} aria-hidden="true" />
      </Button>
    ),
    overlays: (
      <>
        <MobileSheet
          title={label}
          open={open}
          close={() => setOpen(false)}
          onClosed={() => {
            if (pending.current) {
              setFocus(pending.current);
              pending.current = undefined;
            } else restore();
          }}
        >
          <div className="oms-explanation">
            <h3>这是什么意思？</h3>
            <p>{meaning}</p>
            <h3>当前计划</h3>
            <div className="oms-facts">
              {revision ? (
                <strong>{revision}</strong>
              ) : (
                !ended && (
                  <span>
                    {plan.spec.title} · v{w?.active_version ?? plan.approved_version ?? plan.version}
                  </span>
                )
              )}
              {w?.as_of && (
                <span>
                  {stale ? "上次记录" : "状态时间"} · {displayTime(w.as_of, true)}
                </span>
              )}
              {holding && (
                <span>
                  持仓 {w.positions} 笔 · {w.remaining == null ? "余量待核对" : Number(w.remaining) + " 手"}
                </span>
              )}
              {!!w?.pending && <span>挂单 {w.pending} 笔</span>}
              {holding && (
                <span>
                  券商止损 ·{" "}
                  {stale || w.protected == null ? "待核对" : "已确认 " + w.protected + "/" + w.positions + " 笔"}
                </span>
              )}
              {!ended && view.detail !== advice && <span>{view.detail}</span>}
              {!ended && view.note && <span>{view.note}</span>}
              {cancellation && <span>{cancellation}</span>}
              {ended && (
                <span>
                  {plan.spec.title} · {label}
                </span>
              )}
            </div>
            <h3>我需要做什么？</h3>
            <p>{advice}</p>

            {readOnly && !ended && <p>当前账户仅支持查看。</p>}
            {blocked && <p>账户交易未开启，暂时不能启动或恢复。</p>}
            {stale && !ended && <p>当前数据可能已过期，请刷新后核对。</p>}
            <Button
              variant="plain"
              className="oms-more-help"
              onClick={() => {
                pending.current = key;
                setOpen(false);
              }}
            >
              查看全部状态说明
              <ChevronRight aria-hidden="true" />
            </Button>
          </div>
        </MobileSheet>
        <MobileFullPage title="计划状态说明" open={!!focus} close={() => setFocus(undefined)} onClosed={restore}>
          {focus && <Glossary focus={focus} />}
        </MobileFullPage>
      </>
    ),
  };
}
