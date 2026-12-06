import { execFileSync } from 'node:child_process';

export function normalizeBuild(value) {
  const sha = typeof value?.source_sha === 'string' && /^[a-f0-9]{40}$/.test(value.source_sha) ? value.source_sha : null;
  const dirty = typeof value?.dirty === 'boolean' ? value.dirty : null;
  return {
    source_sha: sha,
    source_tag: sha && dirty === false && typeof value?.source_tag === 'string' && /^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$/.test(value.source_tag) ? value.source_tag : null,
    dirty,
    built_at: typeof value?.built_at === 'string' && /(?:Z|\+00:00)$/.test(value.built_at) && Number.isFinite(Date.parse(value.built_at)) ? value.built_at : null,
  };
}

export function buildInfo() {
  if (process.env.MW_BUILD_INFO) return normalizeBuild(JSON.parse(process.env.MW_BUILD_INFO));
  try {
    const git = (...args) => execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    if (!git('ls-files', '--', '.')) return normalizeBuild(null);
    const source_sha = git('rev-parse', 'HEAD');
    const dirty = Boolean(git('status', '--porcelain'));
    let source_tag = null;
    if (!dirty) {
      try { source_tag = git('describe', '--tags', '--exact-match', 'HEAD'); } catch { /* No exact tag. */ }
    }
    return normalizeBuild({ source_sha, source_tag, dirty, built_at: new Date().toISOString() });
  } catch {
    return normalizeBuild(null);
  }
}
