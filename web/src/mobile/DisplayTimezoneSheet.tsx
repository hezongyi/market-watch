import { displayZones } from "./displayZones";
import { useContext, useEffect, useMemo, useState } from "react";
import { DisplayPreferences } from "./displayPreferences";
import { offsetLabel } from "../time/chartTime";
import { Input } from "./components/ui/input";
import { Button } from "./components/ui/button";
import { Field, FieldLabel, FieldDescription } from "./components/ui/field";
import { RadioGroup, RadioGroupItem } from "./components/ui/radio-group";

export default function DisplayTimezoneSheet({ online }: { online: boolean }) {
  const prefs = useContext(DisplayPreferences);
  const [query, setQuery] = useState(""),
    [selected, setSelected] = useState(prefs.zone);
  useEffect(() => setSelected(prefs.zone), [prefs.zone]);
  const zones = useMemo(() => {
    return [
      ...new Set([
        "Asia/Shanghai",
        "UTC",
        "America/New_York",
        "Europe/London",
        prefs.zone,
        ...displayZones,
      ]),
    ];
  }, [prefs.zone]);
  const matches = zones.filter((zone) =>
    `${zone.replaceAll("_", " ")} ${zone} ${zone === "Asia/Shanghai" ? "北京时间 UTC+8" : offsetLabel(Date.now(), zone)}`
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  return (
    <div className="more-panel display-timezone-panel">
      <Field>
        <FieldLabel htmlFor="timezone-search">显示时区</FieldLabel>
        <Input
          id="timezone-search"
          placeholder="搜索城市、时区或 UTC 偏移"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <FieldDescription>
          手机页面、图表及新告警通知使用同一时区。交易日界线、维护计划和静默时段保持原设置。
        </FieldDescription>
      </Field>
      <RadioGroup
        aria-label="选择显示时区"
        value={selected}
        onValueChange={(value) => setSelected(String(value))}
        disabled={prefs.saving || !online}
        className="display-timezone-options"
      >
        {matches.map((zone) => (
          <label className="display-timezone-option" key={zone}>
            <RadioGroupItem value={zone} />
            <span>
              {zone === "Asia/Shanghai"
                ? "北京时间"
                : zone === "UTC"
                  ? "协调世界时"
                  : zone.replaceAll("_", " ")}
              <small>
                {offsetLabel(Date.now(), zone)}
                {zone === "Asia/Shanghai" ? " · Asia/Shanghai" : ""}
              </small>
            </span>
          </label>
        ))}
      </RadioGroup>
      {!matches.length && <p className="more-description">没有匹配的时区</p>}
      <div className="display-timezone-save">
        {!online && <p>联网后可修改</p>}
        {prefs.error && (
          <p className="mobile-inline-error" role="alert">
            {prefs.error}
          </p>
        )}
        <Button
          disabled={!online || prefs.saving || selected === prefs.zone}
          onClick={() => void prefs.save(selected)}
        >
          {prefs.saving ? "正在保存…" : "应用时区"}
        </Button>
      </div>
    </div>
  );
}
