import { Check, ChevronRight, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

export function EntrySectionHead({title, action}:{title:string; action?:ReactNode}) {
  return <div className="trading-entry-section-head">
    <h3>{title}</h3>
    {action}
  </div>;
}

export function EntryGroup({children}:{children:ReactNode}) {
  return <div className="trading-entry-group">{children}</div>;
}

export function EntryRow({icon: Icon, title, hint, end, onClick, disabled, selected}:{
  icon?:LucideIcon; title:string; hint?:ReactNode; end?:ReactNode;
  onClick?(): void; disabled?: boolean; selected?: boolean;
}) {
  const content = <>
    {Icon && <span className="trading-entry-glyph"><Icon size={19} aria-hidden="true" /></span>}
    <span className="trading-entry-copy">
      <strong>{title}</strong>
      {hint && <small>{hint}</small>}
    </span>
    {end ?? (onClick && <ChevronRight className="trading-entry-chevron" size={16} aria-hidden="true" />)}
  </>;
  if (onClick) return <button type="button" className="trading-entry-row" aria-pressed={selected} data-selected={selected || undefined}
    disabled={disabled} onClick={onClick}>{content}</button>;
  return <div className="trading-entry-row" data-selected={selected || undefined}>{content}</div>;
}

export function EntryCheck({on}:{on:boolean}) {
  return <span className={"trading-entry-check" + (on ? " checked" : "")} aria-hidden="true">
    {on && <Check size={14} strokeWidth={3} />}
  </span>;
}

// The same inset surface is used inside sheets and full-page flows.
export function TradingCard({children, title}:{children:ReactNode; title?:string}) {
  return <section className="trading-card">
    {title && <h3>{title}</h3>}
    {children}
  </section>;
}
