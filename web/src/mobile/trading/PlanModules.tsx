import { stopSummary } from "./StopFields";
import type { ReactNode } from "react";
import { ChevronDown, Layers, LogIn, LogOut, ShieldCheck } from "lucide-react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../components/ui/collapsible";
import PositionRules, { isProtectionRule, triggerNames, type Rule, type RuleContext } from "./PositionRules";
import type { ScaleIn } from "./ScaleInRules";

const modules = {
  entry: { title: "入场", icon: LogIn },
  protection: { title: "保护", icon: ShieldCheck },
  add: { title: "加仓", icon: Layers },
  exit: { title: "平仓", icon: LogOut },
};

export type PlanModuleName = keyof typeof modules;

// The RuleRow from the v2.3 preview, with a Base UI trigger for the live form.
function RuleRow({ name, summary, disabled, unavailable, badge }: {
  name: PlanModuleName; summary?: string; disabled?: boolean; unavailable?:boolean; badge?: string;
}) {
  const { title, icon: Icon } = modules[name];
  if(unavailable)return <div className="plan-editor-trigger" aria-disabled="true">
    <span className="plan-rule-glyph"><Icon size={19}/></span><span className="plan-rule-copy"><strong>加仓</strong></span>
    <small>暂不开放</small>
  </div>;
  return <CollapsibleTrigger className="plan-editor-trigger" disabled={disabled}>
    <span className="plan-rule-glyph"><Icon size={19} strokeWidth={1.8} aria-hidden="true" /></span>
    <span className="plan-rule-copy"><strong>{title}</strong>{!badge && <small>{summary || "未设置"}</small>}</span>
    {badge && <span className="entry-method">{badge}</span>}
    {!badge && !summary && <span className="plan-rule-value" aria-hidden="true">添加</span>}
    <ChevronDown className="trading-entry-chevron" size={16} strokeWidth={1.8} aria-hidden="true" />
  </CollapsibleTrigger>;
}

export function PlanModule({ name, summary, open, onToggle, disabled, unavailable, badge, children }: {
  name: PlanModuleName; summary?: string; open: boolean; onToggle(open: boolean): void;
  disabled?: boolean; unavailable?:boolean; badge?: string; children: ReactNode;
}) {
  return <Collapsible className="plan-editor-module" data-module={name} open={open} onOpenChange={onToggle}>
    <RuleRow unavailable={unavailable} badge={open?badge:undefined} name={name} summary={summary} disabled={disabled} />
    <CollapsibleContent className="plan-editor-module-body">{children}</CollapsibleContent>
  </Collapsible>;
}

export function PlanRuleModule({ name, rules, change, open, onToggle, disabled, context }: {
  name: "protection" | "exit"; rules: Rule[]; change(rules: Rule[]): void;
  open: boolean; onToggle(open: boolean): void; disabled?: boolean;
  context?:RuleContext;
}) {
  const matches = (rule: Rule) => isProtectionRule(rule) === (name === "protection");
  const sectionRules = rules.filter(matches);
  const first = sectionRules[0];
  const action = first && (first.action === "be" ? "保本" : first.action === "stop" ? "收紧止损"
    : first.managed_exit?.protection ? stopSummary(first.managed_exit.protection) : first.action === "trail" ? "移动保护" : first.action === "broker_tp" ? `券商止盈 ${first.tp ?? ""}`
    : first.action === "clear_tp" ? "清除券商止盈" : first.action === "fixed" ? `平 ${first.lots ?? "指定"} 手`
    : first.action === "portion" ? `平 1 份 · 共 ${first.portions} 份` : first.action==="third"?"平原仓 1/3"
    : first.action === "part" ? `平原仓 ${first.percent || "…"}%` : "平清余仓");
  const condition = first?.managed_kind ? [triggerNames[first.managed_kind],first.managed_exit?.candle?.timeframe,first.value].filter(Boolean).join(" ")
    : first?.value && (first.unit === "r" ? `${first.value}R` : `${first.unit === "below" ? "≤" : "≥"} ${first.value}`);
  const summary = first && [condition, action, sectionRules.length > 1 && `共 ${sectionRules.length} 条`].filter(Boolean).join(" · ");
  const inherited=name==="protection"&&context?.inheritedGuard;
  const text=inherited?["原成交柱保护 "+inherited,summary].filter(Boolean).join(" · "):summary;
  return <PlanModule name={name} summary={text} open={open} onToggle={onToggle} disabled={disabled}>
    <PositionRules fixed module={name} rules={sectionRules} disabled={!!disabled} context={context}
      change={next => {
        let index = 0;
        const updated = rules.flatMap(rule => matches(rule) ? next.slice(index, ++index) : [rule]);
        const count = (!sectionRules.some(r=>r.portions) && rules.find(r=>r.portions)?.portions)
          || next.find(r=>r.portions)?.portions;
        change([...updated, ...next.slice(index)].map(r=>r.action==="portion" && count?{...r,portions:count}:r));
      }} />
  </PlanModule>;
}

export function scaleSummary(scale?: ScaleIn) {
  if (!scale) return undefined;
  if(scale.policy)return [scale.policy.once&&"首仓后一次",scale.policy.daily&&(scale.policy.daily==="limit"?"每日回撤":"每日破位"),scale.policy.repeat&&scale.policy.repeat+" 反转",scale.policy.total_lots&&"上限 "+scale.policy.total_lots+" 手"].filter(Boolean).join(" · ");
  const condition = scale.threshold && (scale.unit === "r" ? `${scale.threshold}R` : scale.threshold);
  return [condition, scale.lots ? `加 ${scale.lots} 手` : "同向加仓一次"].filter(Boolean).join(" · ");
}
