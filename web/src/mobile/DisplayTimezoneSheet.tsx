import { displayZones } from "./displayZones";
import { useContext, useEffect, useMemo, useState } from "react";
import { DisplayPreferences } from "./displayPreferences";
import { offsetLabel } from "../time/chartTime";
import { Search } from "lucide-react";
import { InputGroup, InputGroupAddon, InputGroupInput } from "./components/ui/input-group";
import { Button } from "./components/ui/button";
import { Field, FieldLabel, FieldDescription } from "./components/ui/field";
import { RadioGroup, RadioGroupItem } from "./components/ui/radio-group";

const cityNames: Record<string, string> = {
  "Asia/Shanghai": "北京时间",
  UTC: "协调世界时",
  "America/New_York": "纽约",
  "Europe/London": "伦敦",
};

export default function DisplayTimezoneSheet({ online, onApplied }: { online: boolean; onApplied(): void }) {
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
  const options = useMemo(() => {
    const now = Date.now();
    return zones.map(zone => ({
      zone,
      name: cityNames[zone] ?? zone.replaceAll("_", " "),
      offset: offsetLabel(now, zone),
    }));
  }, [zones]);
  const search = query.trim().toLowerCase().replaceAll("_", " ");
  const matches = options.filter(({ zone, name, offset }) =>
    `${name} ${zone === "Asia/Shanghai" ? "上海" : ""} ${zone.replaceAll("_", " ")} ${offset}`.toLowerCase().includes(search),
  );
  return (
    <div className="more-panel display-timezone-panel">
      <Field>
        <FieldLabel className="sr-only" htmlFor="timezone-search">显示时区</FieldLabel>
        <InputGroup>
          <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
          <InputGroupInput
            id="timezone-search"
            placeholder="搜索城市、时区或 UTC 偏移"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </InputGroup>
        <FieldDescription>
          用于手机页面、图表和新告警。交易日界线、维护计划与静默时段沿用原设置。
        </FieldDescription>
      </Field>
      <RadioGroup
        aria-label="选择显示时区"
        value={selected}
        onValueChange={(value) => setSelected(String(value))}
        disabled={prefs.saving || !online}
        className="display-timezone-options"
      >
        {matches.map(({ zone, name, offset }) => (
          <RadioGroupItem
            variant="row"
            key={zone}
            value={zone}
            aria-label={`${name} ${cityNames[zone] ? zone.replaceAll("_", " ") : ""} ${offset}`}
            className="display-timezone-option"
          >
            <span className="zone-name">{name}</span>
            <small>{offset}</small>
          </RadioGroupItem>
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
          onClick={async () => { if (await prefs.save(selected)) onApplied(); }}
        >
          {prefs.saving ? "正在保存…" : "应用时区"}
        </Button>
      </div>
    </div>
  );
}
