export type BuildInfo = {
  source_sha: string | null;
  source_tag: string | null;
  dirty: boolean | null;
  built_at: string | null;
};
export type RoleHealth = {
  role: string;
  state: string;
  checked_at: number | null;
  started_at: number | null;
  build: BuildInfo;
};
export type HealthResponse = {
  build: BuildInfo;
  ntfy_configured?: boolean;
  oms_development_simulation?:boolean;
  delivery_enabled?: boolean;
  roles: RoleHealth[];
};
const object = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' ? value as Record<string, unknown> : {};
export function parseBuild(value: unknown): BuildInfo {
  const row = object(value);
  const source_sha = typeof row.source_sha === 'string' && /^[a-f0-9]{40}$/.test(row.source_sha) ? row.source_sha : null;
  const dirty = typeof row.dirty === 'boolean' ? row.dirty : null;
  return {
    source_sha, dirty,
    source_tag: source_sha && dirty === false && typeof row.source_tag === 'string' && /^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$/.test(row.source_tag) ? row.source_tag : null,
    built_at: typeof row.built_at === 'string' && /(?:Z|\+00:00)$/.test(row.built_at) && Number.isFinite(Date.parse(row.built_at)) ? row.built_at : null,
  };
}
const stamp = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
export function parseHealth(value: unknown): HealthResponse {
  const row = object(value);
  const roles = ['market_runtime', 'data_runtime', 'notification_runtime', 'trading_runtime'].flatMap(key =>
    (Array.isArray(row[key]) ? row[key] as unknown[] : []).map(value => {
      const role = object(value);
      return {
        role: typeof role.role === 'string' && /^[a-z0-9_:.-]{1,100}$/.test(role.role) ? role.role : 'unknown',
        state: typeof role.state === 'string' && /^[a-z_]{1,40}$/.test(role.state) ? role.state : 'unknown',
        checked_at: stamp(role.checked_at), started_at: stamp(role.started_at), build: parseBuild(role.build),
      };
    }));
  return {
    build: parseBuild(row.build), roles,
    oms_development_simulation: row.oms_development_simulation===true,
    ntfy_configured: typeof row.ntfy_configured === 'boolean' ? row.ntfy_configured : undefined,
    delivery_enabled: typeof row.delivery_enabled === 'boolean' ? row.delivery_enabled : undefined,
  };
}
export function buildLabel(build: BuildInfo) {
  return build.source_tag || (build.source_sha ? `${build.source_sha.slice(0, 12)}${build.dirty ? ' · 含未提交修改' : ''}` : '未知');
}
declare const __MW_BUILD_INFO__: unknown;
// Replaced once by Vite in the executing bundle. A server update cannot change it.
export const WEB_BUILD = parseBuild(typeof __MW_BUILD_INFO__ === 'undefined' ? undefined : __MW_BUILD_INFO__);
