import { type RefObject } from "react";
import { RefreshCw } from "lucide-react";
import { MOBILE_OVERLAYS } from "./WatchOverlays";
import { PULL_THRESHOLD, usePullRefresh } from "./usePullRefresh";

/** Page gestures may use the document scroller, or the native chart's toolbar. */
export default function PagePullRefresh({ surface, enabled, refreshing, refresh, scope, toolbar }: {
  surface: RefObject<HTMLElement | null>; enabled: boolean; refreshing: boolean;
  refresh(): void; scope?: string; toolbar?: boolean;
}) {
  // Resolve after commit: the chart adapter installs its own same-origin document.
  const target = () => toolbar ? surface.current?.querySelector("iframe")?.contentDocument?.body : surface.current;
  const distance = usePullRefresh(target, enabled, refreshing, refresh, scope, event => {
    if (document.hidden || document.querySelector(MOBILE_OVERLAYS)) return false;
    const element = event.target as Element | null;
    if (!element?.closest || element.closest('input,textarea,select,[role="slider"],[contenteditable="true"]')) return false;
    if (toolbar) return Boolean(element.closest(".mw-mobile-header-row"));
    for (let el: Element | null = element; el; el = el.parentElement) {
      if (el.scrollTop > 0) return false;
    }
    return (document.scrollingElement?.scrollTop ?? 0) <= 0;
  });
  if (!distance && !refreshing) return null;
  return <div className="mobile-pull-refresh page-pull-feedback" role="status"
    data-refreshing={refreshing || undefined} style={{ height: refreshing ? PULL_THRESHOLD : distance }}>
    <RefreshCw aria-hidden="true" style={refreshing ? undefined : { transform: `rotate(${distance * 3}deg)` }} />
    {refreshing ? "正在刷新…" : distance >= PULL_THRESHOLD ? "松开刷新" : "下拉刷新"}
  </div>;
}
