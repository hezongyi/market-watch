import { useEffect, useRef, useState, type RefObject } from "react";

export const PULL_THRESHOLD = 56;
export function usePullRefresh(target: RefObject<HTMLElement | null> | (() => HTMLElement | null | undefined), enabled: boolean, refreshing: boolean, refresh: () => void, scope?: string, canStart?: (event: TouchEvent) => boolean) {
  const [distance, setDistance] = useState(0);
  const current = useRef({ refreshing, refresh, target, canStart });
  current.current = { refreshing, refresh, target, canStart };
  useEffect(() => {
    const source = current.current.target;
    const node = typeof source === "function" ? source() : source.current;
    setDistance(0);
    if (!node || !enabled) return;
    let start: {x:number;y:number} | undefined, amount = 0, frame: number | undefined, nextDistance = 0;
    const clearFrame = () => {
      if (frame === undefined) return;
      cancelAnimationFrame(frame);
      frame = undefined;
    };
    const queueDistance = (value: number) => {
      nextDistance = value;
      if (frame !== undefined) return;
      frame = requestAnimationFrame(() => {
        frame = undefined;
        setDistance(nextDistance);
      });
    };
    const reset = () => { start = undefined; amount = 0; clearFrame(); setDistance(0); };
    const begin = (event: TouchEvent) => {
      if (event.touches.length !== 1 || node.scrollTop > 0 || current.current.refreshing || current.current.canStart?.(event) === false) return reset();
      const point = event.touches[0]; start = {x:point.clientX,y:point.clientY};
    };
    const move = (event: TouchEvent) => {
      if (!start) return;
      if (event.touches.length !== 1) return reset();
      const point = event.touches[0], dy = point.clientY-start.y, dx = Math.abs(point.clientX-start.x);
      if (Math.max(Math.abs(dy), dx) < 8) return;
      if (dy <= 0 || dx > dy) return reset();
      if (event.cancelable) event.preventDefault();
      amount = Math.min(84, dy * 0.45); queueDistance(amount);
    };
    const end = () => {
      const ready = amount >= PULL_THRESHOLD; reset();
      if (ready && !current.current.refreshing) current.current.refresh();
    };
    node.addEventListener("touchstart", begin, {passive:true});
    node.addEventListener("touchmove", move, {passive:false});
    node.addEventListener("touchend", end);
    node.addEventListener("touchcancel", reset);
    return () => {
      clearFrame();
      node.removeEventListener("touchstart", begin); node.removeEventListener("touchmove", move);
      node.removeEventListener("touchend", end); node.removeEventListener("touchcancel", reset);
    };
  }, [enabled, scope]);
  return distance;
}
