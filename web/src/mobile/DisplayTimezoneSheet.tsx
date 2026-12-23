import { useVisibleRows } from "./useVisibleRows";
import { displayZones } from "./displayZones";
import { Fragment, useLayoutEffect, useRef, useContext, useEffect, useMemo, useState } from "react";
import { DisplayPreferences } from "./displayPreferences";
import { offsetLabel } from "../time/chartTime";
import { Search, X } from "lucide-react";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "./components/ui/input-group";
import { Button } from "./components/ui/button";
import { Field, FieldLabel, FieldDescription } from "./components/ui/field";
import { RadioGroup, RadioGroupItem } from "./components/ui/radio-group";
import { cityNames } from "./displayZoneNames";

const favorites = ["Asia/Shanghai", "UTC", "America/New_York", "Europe/London", "Asia/Tokyo", "Asia/Hong_Kong"];

export default function DisplayTimezoneSheet({ online, onApplied }: { online: boolean; onApplied(): void }) {
  const prefs = useContext(DisplayPreferences);
  const [query, setQuery] = useState(""),
    [selected, setSelected] = useState(prefs.zone);
  useEffect(() => setSelected(prefs.zone), [prefs.zone]);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { list.current?.scrollTo(0, 0); }, [query]);
  const zones = useMemo(() => [...new Set([prefs.zone, ...favorites, ...displayZones])], [prefs.zone]);
  const firstOther = zones.find(zone => zone !== prefs.zone && !favorites.includes(zone));
  const search = query.trim().toLowerCase().replaceAll("_", " ");
  const matches = useMemo(() => {
    if (!search) return zones;
    const now = Date.now();
    return zones.filter(zone =>
      `${cityNames[zone] ?? ""} ${zone === "Asia/Shanghai" ? "上海" : ""} ${zone.replaceAll("_", " ")}`.toLowerCase().includes(search) ||
      (/^(?:u|ut|utc|[+0-9:-])/.test(search) && offsetLabel(now, zone).toLowerCase().includes(search)),
    );
  }, [zones, search]);
  const visible = useVisibleRows(matches.length, search, 12);
  const options = useMemo(() => {
    const now = Date.now();
    return matches.slice(0, visible.limit).map(zone => ({
      zone, name: cityNames[zone] ?? zone.replaceAll("_", " "), offset: offsetLabel(now, zone),
    }));
  }, [matches, visible.limit]);
  return (
    <div className="more-panel display-timezone-panel">
      <Field>
        <FieldLabel className="sr-only" htmlFor="timezone-search">显示时区</FieldLabel>
        <InputGroup>
          <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
          <InputGroupInput
            ref={input}
            id="timezone-search"
            placeholder="搜索城市、时区或 UTC 偏移"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          {query && <InputGroupAddon align="inline-end">
            <InputGroupButton className="zone-clear" aria-label="清空时区搜索" onClick={() => { setQuery(""); input.current?.focus(); }}>
              <X aria-hidden="true" />
            </InputGroupButton>
          </InputGroupAddon>}
        </InputGroup>
        <FieldDescription>
          用于手机页面、图表和新告警。交易日界线、维护计划与静默时段沿用原设置。
        </FieldDescription>
      </Field>
      <RadioGroup
        ref={list}
        aria-label="选择显示时区"
        value={selected}
        onValueChange={(value) => setSelected(String(value))}
        disabled={prefs.saving || !online}
        className="display-timezone-options"
      >
        {options.map(({ zone, name, offset }) => (
          <Fragment key={zone}>
            {!search && (zone === prefs.zone || zone === firstOther) &&
              <span className="zone-section">{zone === firstOther ? "其他时区" : "当前与常用"}</span>}
            <RadioGroupItem
              variant="row"
              value={zone}
              aria-label={`${name} ${zone.replaceAll("_", " ")} ${offset}`}
              className="display-timezone-option"
            >
              <span className="zone-name">{name}</span>
              <small>{offset}</small>
            </RadioGroupItem>
          </Fragment>
        ))}
        {visible.limit < matches.length && (
          <Button ref={visible.end} type="button" variant="ghost" onClick={visible.more}>显示更多时区</Button>
        )}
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
