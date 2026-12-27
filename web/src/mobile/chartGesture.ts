import { useRef, type PointerEvent } from "react";
// Keep zoom and pan from confirming a price in either chart.
export function useChartGesture(cancel: () => void) {
  const pointer = useRef("");
  const down = useRef({ x: 0, y: 0, at: 0 });
  return {
    pointer,
    down,
    handlers: {
      onPointerDownCapture(e: PointerEvent) {
        pointer.current = e.isPrimary ? e.pointerType : "pan";
        down.current = { x: e.clientX, y: e.clientY, at: performance.now() };
        if (!e.isPrimary) cancel();
      },
      onPointerMoveCapture(e: PointerEvent) {
        if (!e.buttons || pointer.current !== "touch") return;
        const { x, y, at } = down.current;
        if (
          performance.now() - at < 200 &&
          Math.hypot(e.clientX - x, e.clientY - y) > 6
        )
          pointer.current = "pan";
      },
    },
  };
}
