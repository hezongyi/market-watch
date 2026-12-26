import { useCallback, useEffect, useRef, useState } from "react";
import { readSnapshot, writeSnapshot, type Profile } from "../cache";
// User edits must survive failures. Late completions belong to their original key.
export function useSaved<T>(
  profile: Profile,
  key: string,
  empty: T,
  valid: (v: T) => boolean,
) {
  const identity = JSON.stringify([profile, key]);
  const [saved, setSaved] = useState<{
    identity: string;
    value: T;
    error?: string;
  }>();
  const writes = useRef<Promise<void>>(Promise.resolve());
  const current = useRef(identity);
  current.current = identity;
  const initial = useRef({ valid, empty });
  initial.current = { valid, empty };
  useEffect(() => {
    let active = true;
    void writes.current
      .then(() => readSnapshot<T>(profile, key))
      .then((row) => {
        if (!active) return;
        const { empty, valid } = initial.current;
        if (row && !valid(row.value)) throw Error();
        setSaved({ identity, value: row?.value ?? empty });
      })
      .catch(() => {
        if (active)
          setSaved({
            identity,
            value: initial.current.empty,
            error: "本机设置读取失败",
          });
      });
    return () => {
      active = false;
    };
  }, [identity]);
  const save = useCallback(
    (value: T) => {
      const task = writes.current
        .then(() => writeSnapshot(profile, key, value))
        .then(() => {
          if (current.current === identity) setSaved({ identity, value });
        });
      writes.current = task.catch(() => {});
      return task;
    },
    [identity],
  );
  return {
    value: saved?.identity === identity ? saved.value : undefined,
    error: saved?.identity === identity ? saved.error : undefined,
    save,
    flush: () => writes.current,
  };
}
