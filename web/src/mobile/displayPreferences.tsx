import { createContext, useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api";
import { validTimeZone } from "../time/chartTime";
import {
  profileActive,
  readSnapshot,
  writeSnapshot,
  type Profile,
} from "./cache";
import { DEFAULT_DISPLAY_ZONE, setDisplayZone } from "./displayTime";
import { logFailure } from "./logs";

export function useMobileDisplay(
  profile: Profile | undefined,
  online: boolean,
) {
  const [zone, setZone] = useState(DEFAULT_DISPLAY_ZONE),
    [ready, setReady] = useState(false);
  const [saving, setSaving] = useState(false),
    [error, setError] = useState("");
  const epoch = useRef(0),
    flight = useRef<symbol | null>(null),
    identity = useRef("");
  const apply = useCallback((value: string) => {
    setDisplayZone(value);
    setZone(value);
  }, []);
  useEffect(() => {
    const generation = ++epoch.current,
      controller = new AbortController();
    if (!profile) {
      identity.current = "";
      flight.current = null;
      setSaving(false);
      apply(DEFAULT_DISPLAY_ZONE);
      setReady(false);
      return;
    }
    const active = () =>
      generation === epoch.current &&
      !controller.signal.aborted &&
      profileActive(profile);
    const key =
      profile.origin + "|" + profile.subject + "|" + profile.generation;
    if (identity.current !== key) {
      identity.current = key;
      flight.current = null;
      setReady(false);
      setSaving(false);
    }
    // A reconnect must not overwrite or invalidate a pending save.
    if (flight.current) return () => controller.abort();
    setError("");
    void (async () => {
      const cached = await readSnapshot<string>(
        profile,
        "display-timezone",
      ).catch(() => undefined);
      if (!active()) return;
      if (cached && validTimeZone(cached.value)) {
        apply(cached.value);
        setReady(true);
      } else apply(DEFAULT_DISPLAY_ZONE);
      if (online)
        try {
          const value = await api<{ timezone: string }>(
            "/settings/mobile-display",
            undefined,
            AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]),
          );
          if (active() && validTimeZone(value.timezone)) {
            apply(value.timezone);
            void writeSnapshot(
              profile,
              "display-timezone",
              value.timezone,
            ).catch(() => {});
          }
        } catch (error) {
          if (active())
            logFailure("设置", "读取显示时区", error, undefined, profile);
        }
      if (active()) setReady(true);
    })();
    return () => {
      controller.abort();
      ++epoch.current;
    };
  }, [profile?.origin, profile?.subject, profile?.generation, online, apply]);
  const save = useCallback(
    async (value: string) => {
      if (!profile || !online || flight.current) return false;
      if (!validTimeZone(value)) {
        setError("请选择有效时区");
        return false;
      }
      ++epoch.current; // Ignore any older settings read.
      const request = Symbol("display-save");
      flight.current = request;
      setSaving(true);
      setError("");
      try {
        const result = await api<{ timezone: string }>(
          "/settings/mobile-display",
          { timezone: value },
          AbortSignal.timeout(10000),
        );
        if (flight.current !== request || !profileActive(profile)) return false;
        apply(result.timezone);
        await writeSnapshot(profile, "display-timezone", result.timezone).catch(
          () => {},
        );
        return true;
      } catch (error) {
        if (flight.current === request && profileActive(profile)) {
          setError(errorMessage(error));
          logFailure("设置", "保存显示时区", error, undefined, profile);
        }
        return false;
      } finally {
        if (flight.current === request) {
          flight.current = null;
          setSaving(false);
        }
      }
    },
    [profile, online, apply],
  );
  // The trading cold start already read the display zone with the account snapshot.
  // Prime it before mounting the cached screen. The effect still refreshes it online.
  const prime = useCallback((owner:Profile, cached?:string) => {
    if (!profileActive(owner) || flight.current) return;
    identity.current = owner.origin + "|" + owner.subject + "|" + owner.generation;
    apply(cached && validTimeZone(cached) ? cached : DEFAULT_DISPLAY_ZONE);
    setReady(true);
  }, [apply]);
  return { zone, ready, saving, error, save, prime };
}
export const DisplayPreferences = createContext({
  zone: DEFAULT_DISPLAY_ZONE,
  ready: true,
  saving: false,
  error: "",
  save: async (_value: string): Promise<boolean> => false,
});
