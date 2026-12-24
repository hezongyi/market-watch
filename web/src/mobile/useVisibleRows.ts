import { useEffect, useRef, useState } from "react";

// Limit initial control mounting, without limiting search or export to visible rows.
export function useVisibleRows(total: number, key: string, batch = 16) {
  const [page, setPage] = useState({ key, limit: batch });
  const limit = key === page.key ? page.limit : batch;
  const end = useRef<HTMLButtonElement>(null);
  const more = () => setPage({ key, limit: limit + batch });
  useEffect(() => {
    const target = end.current;
    if (!target || limit >= total || typeof IntersectionObserver === "undefined") return;
    let current = true;
    const observer = new IntersectionObserver(entries => {
      if (current && entries.some(entry => entry.isIntersecting)) {
        observer.disconnect();
        setPage({ key, limit: limit + batch });
      }
    }, { root: target.closest(".display-timezone-options, .mobile-drawer-scroll"), rootMargin: "180px 0px" });
    observer.observe(target);
    return () => { current = false; observer.disconnect(); };
  }, [key, limit, total, batch]);
  return { end, limit, more };
}
