import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { useBeforeUnload, useBlocker } from "react-router-dom";
import { ArrowLeft, Ellipsis } from "lucide-react";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { MobileConfirm, useOverlayBack } from "../WatchOverlays";
import "./plan-full-page.css";

export default function PlanFullPage({ title, subtitle, entryKey, positions, busy, dirty, allowNavigation, back, manage, children }: {
  title: string;
  subtitle?: ReactNode;
  entryKey: string;
  positions: Map<string, number>;
  allowNavigation: RefObject<boolean>;
  busy: boolean;
  dirty: boolean;
  back(): void;
  manage?(): void;
  children(footer: HTMLDivElement | null): ReactNode;
}) {
  const page = useRef<HTMLElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [footer, setFooter] = useState<HTMLDivElement | null>(null);
  const [discard, setDiscard] = useState(false);
  const blocker = useBlocker(({ currentLocation, nextLocation }) => !allowNavigation.current && (busy || dirty) &&
    currentLocation.key !== nextLocation.key);
  useBeforeUnload(event => { if (dirty || busy) { event.preventDefault(); event.returnValue = ""; } });
  useEffect(() => { if (busy && blocker.state === "blocked") blocker.reset(); }, [blocker, busy]);
  const leave = () => { if (!busy) dirty ? setDiscard(true) : back(); };
  const blockedBack = blocker.state === "blocked" && !busy;
  useOverlayBack(page, leave);
  useLayoutEffect(() => {
    const surface = scroll.current;
    if (!surface) return;
    const savedTop = positions.get(entryKey) ?? 0;
    surface.scrollTop = savedTop;
    heading.current?.focus({ preventScroll: true });
    const frame = requestAnimationFrame(() => { surface.scrollTop = savedTop; });
    return () => cancelAnimationFrame(frame);
  }, [entryKey, positions]);
  return <section ref={page} className="trading-full-page trading-plan-page mobile-controls"
    aria-labelledby="trading-plan-title" data-mobile-overlay="true" data-mobile-dirty={dirty || undefined}>
    <header className="trading-full-header">
      <HeaderIconButton icon={ArrowLeft} label="返回" disabled={busy} onClick={leave} />
      <div className="trading-plan-heading">
        <h1 id="trading-plan-title" ref={heading} tabIndex={-1}>{title}</h1>
        {subtitle}
      </div>
      {manage && <HeaderIconButton icon={Ellipsis} label="计划管理" disabled={busy} onClick={manage} />}
    </header>
    <div ref={scroll} className="trading-full-scroll trading-plan-scroll"
      onScroll={event => positions.set(entryKey, event.currentTarget.scrollTop)}>{children(footer)}</div>
    <div ref={setFooter} className="trading-plan-footer" />
    {(discard || blockedBack) && <MobileConfirm title="放弃未保存的修改？" description="可以返回继续编辑。"
      actionLabel="放弃修改" cancelLabel="继续编辑" destructive onClose={() => {
        setDiscard(false);
        if (blocker.state === "blocked") blocker.reset();
      }}
      onAccept={() => {
        setDiscard(false);
        if (blocker.state === "blocked") blocker.proceed();
        else back();
      }} />}
  </section>;
}
