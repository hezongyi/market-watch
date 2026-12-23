import { ArrowUpRight, Database, ScrollText } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "./components/ui/button";

function ShortcutArtwork({ logs }: { logs: boolean }) {
  return (
    <svg aria-hidden="true" className="more-motif" viewBox="0 0 106 68" preserveAspectRatio="xMaxYMid meet">
      {logs ? [
        [39, 7, 32, .16], [19, 19, 44, .34], [33, 31, 23, .24],
        [10, 43, 38, .18], [28, 55, 28, .12],
      ].map(([x, y, width, opacity]) => (
        <g key={y} transform={`translate(${x} ${y})`} opacity={opacity}>
          <rect rx="2" width="5" height="5" />
          <rect x="11" width={width} height="5" rx="2.5" />
          <rect x={width + 17} width="18" height="5" rx="2.5" opacity=".58" />
        </g>
      )) : [
        [35, 11], [40, 7], [29, 14], [17, 9], [23, 11], [6, 16], [11, 9],
      ].map(([y, height], index) => (
        <g key={y} transform={`translate(${index * 15 + 8} ${y})`} opacity={.13 + index * .036}>
          <rect width="8" height={height} rx="2" />
          <path d={`M4 -5v${height + 10}`} stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </g>
      ))}
    </svg>
  );
}

export default function MoreShortcuts({ openLogs }: { openLogs(): void }) {
  return (
    <div className="more-shortcuts">
      <Link to="/data" state={{ fromMore: true }} className="more-tile more-data-link" aria-label="数据管理，自建行情与来源">
        <ShortcutArtwork logs={false} />
        <span><Database aria-hidden="true" /></span>
        <strong>数据管理<ArrowUpRight aria-hidden="true" /></strong>
        <small>自建行情与来源</small>
      </Link>
      <Button variant="plain" className="more-tile more-logs-link" onClick={openLogs} aria-haspopup="dialog">
        <ShortcutArtwork logs />
        <span><ScrollText aria-hidden="true" /></span>
        <strong>运行日志<ArrowUpRight aria-hidden="true" /></strong>
        <small>本机与交易事件</small>
      </Button>
    </div>
  );
}
