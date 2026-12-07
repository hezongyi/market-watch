import { useEffect, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { api, errorMessage } from '../api';
import type { Profile } from './cache';
import { displayTime } from './displayTime';
import { Button } from './components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from './components/ui/collapsible';

type Status = 'valid' | 'expiring' | 'expired' | 'not_yet_valid' | 'missing' | 'identity_mismatch' | 'invalid';
const labels: Record<Status, string> = {
  valid: '有效', expiring: '即将到期', expired: '已到期', not_yet_valid: '尚未生效',
  missing: '缺少配置', identity_mismatch: '身份不符', invalid: '配置无效',
};
type SessionHealth = {
  checked_at: number;
  expiring_within_ms: number;
  unused_profiles: string[];
  items: {
    dataset_id: string | null;
    identity: { source: string; channel: string; environment: string; provider_symbol: string };
    profile_revision: string | null;
    reviewed_start: string | null;
    reviewed_end: string | null;
    status: Status;
    market_session: 'closed' | 'scheduled_open' | 'unknown';
  }[];
};

// Keep the last evidence in the page across Drawer exits; an exit cancels reads.
export function useSessionHealth(active: boolean, online: boolean, profile?: Profile) {
  const [data, setData] = useState<SessionHealth>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => { setData(undefined); setError(''); }, [profile?.origin, profile?.subject, profile?.generation]);
  useEffect(() => {
    if (!active || !online) { setBusy(false); return; }
    let live = true;
    let controller: AbortController | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function read() {
      if (!live || document.hidden) return;
      clearTimeout(timer);
      controller?.abort();
      const request = new AbortController();
      controller = request;
      setBusy(true);
      try {
        const value = await api<SessionHealth>('/market-data/live/session-config', undefined, request.signal);
        if (!Array.isArray(value.items) || !Number.isFinite(value.checked_at)) throw Error('时段配置响应无法读取');
        if (live && !request.signal.aborted) { setData(value); setError(''); }
      } catch (error) {
        if (live && !request.signal.aborted) setError(errorMessage(error));
      } finally {
        if (live && !request.signal.aborted) { setBusy(false); timer = setTimeout(() => void read(), 30_000); }
      }
    }
    const visibility = () => {
      clearTimeout(timer);
      controller?.abort();
      setBusy(false);
      if (!document.hidden) void read();
    };
    void read();
    document.addEventListener('visibilitychange', visibility);
    return () => { live = false; clearTimeout(timer); controller?.abort(); document.removeEventListener('visibilitychange', visibility); };
  }, [active, online, revision, profile?.origin, profile?.subject, profile?.generation]);
  return { data, error, busy, online, refresh: () => setRevision(value => value + 1) };
}

export default function SessionHealthPanel({ state }: { state: ReturnType<typeof useSessionHealth> }) {
  const { data, error, busy, online, refresh } = state;
  const affected = data?.items.filter(row => row.status !== 'valid').length || 0;
  return <Collapsible className="more-environment" data-session-health>
    <CollapsibleTrigger render={<Button variant="ghost" className="more-environment-trigger" />}>
      时段配置 · {(!online || error) && data ? '上次核对 · ' : ''}{data ? data.items.length ? affected ? `${affected} 项需核对` : '有效' : '无待核对品种' : '尚未核对'}
      <ChevronDown data-icon="inline-end" aria-hidden="true" />
    </CollapsibleTrigger>
    <CollapsibleContent>
      <p className="more-description">时段配置与行情新鲜度分别核对。{data ? `截止前 ${data.expiring_within_ms / 3_600_000} 小时提示。` : ''}</p>
      {data && <p className="more-description">{!online || error ? '上次核对' : '核对时间'}：{displayTime(data.checked_at)}</p>}
      {error && <p className="mobile-inline-error" role="alert">{error}</p>}
      <dl className="mobile-facts more-facts">
        {data?.items.map((row, index) => <div className="more-fact-wide" key={row.dataset_id || `${row.identity.provider_symbol}-${index}`}>
          <dt>{row.identity.provider_symbol} · {row.identity.source}</dt>
          <dd>{labels[row.status] || '配置无效'} · {row.market_session === 'closed' ? '休市' : row.market_session === 'scheduled_open' ? '计划开市' : '市场时段未知'}</dd>
          <dd>审核窗口：{row.reviewed_start ? displayTime(Date.parse(row.reviewed_start)) : '未知'} 至 {row.reviewed_end ? displayTime(Date.parse(row.reviewed_end)) : '未知'}</dd>
          <dd className="more-version">{row.profile_revision || '无审核版本'}</dd>
        </div>)}
      </dl>
      {!!data?.unused_profiles.length && <p className="more-description">无对应目标的配置：{data.unused_profiles.join('、')}</p>}
      <Button variant="outline" disabled={!online || busy} onClick={refresh}>{busy ? '正在读取时段…' : '刷新时段配置'}</Button>
    </CollapsibleContent>
  </Collapsible>;
}
