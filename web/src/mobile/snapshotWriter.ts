import { profileActive, writeSnapshot, type Profile } from "./cache";

/** Quotes remain live in memory; replace the disposable disk snapshot at most once a second. */
export function snapshotWriter<T>(profile: Profile, name: string) {
  let pending: T | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let writing = Promise.resolve();
  const flush = () => {
    clearTimeout(timer);
    timer = undefined;
    if (pending === undefined) return writing;
    const value = pending;
    pending = undefined;
    writing = writing.then(async () => {
      if (profileActive(profile)) await writeSnapshot(profile, name, value);
    }).catch(() => {});
    return writing;
  };
  return {
    stage(value: T) {
      pending = value;
      // Do not debounce indefinitely during a continuously moving market.
      timer ??= setTimeout(() => void flush(), 1000);
    },
    flush,
  };
}
