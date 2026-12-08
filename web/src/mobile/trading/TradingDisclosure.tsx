import type { ReactNode } from "react";
import { ChevronRight } from "lucide-react";

export default function TradingDisclosure({ title, meta, children }: {
  title: string; meta?: string; children: ReactNode;
}) {
  return <details className="trading-history">
    <summary><span>{title}</span>{meta && <small>{meta}</small>}<ChevronRight aria-hidden="true" /></summary>
    {children}
  </details>;
}
