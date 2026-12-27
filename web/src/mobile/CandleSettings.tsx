import { useState } from "react";
import { ArrowRightLeft, Grid2x2, Moon, Square, Sun } from "lucide-react";
import { HeaderIconButton } from "./components/HeaderIconButton";
import { Button } from "./components/ui/button";
import { Switch } from "./components/ui/switch";
import { RadioGroup, RadioGroupItem } from "./components/ui/radio-group";
import { palette, styles, papers, backgrounds, usePalette, type Palette } from "./candlePalette";
import { displayLocalTime } from "./displayTime";
import MobileSheet from "./MobileSheet";
import "./candle-settings.css";

// Fixed EURUSD H4 sample shared by all styles. No live quote subscription.
const sampleDay = (t: number) => displayLocalTime(t).split(" ")[0].slice(-5).replace("-", "/");
const rows = [
  [1797458400000.0, 1.06665, 1.06804, 1.06661, 1.06753],
  [1797472800000.0, 1.06751, 1.06827, 1.06751, 1.06772],
  [1797487200000.0, 1.06773, 1.07086, 1.06726, 1.07009],
  [1797501600000.0, 1.0701, 1.07224, 1.0694, 1.07],
  [1797516000000.0, 1.06999, 1.07193, 1.06834, 1.07144],
  [1797530400000.0, 1.07145, 1.07312, 1.07109, 1.07246],
  [1797544800000.0, 1.07224, 1.07379, 1.07177, 1.07362],
  [1797559200000.0, 1.07361, 1.07379, 1.07263, 1.07357],
  [1797573600000.0, 1.07357, 1.07456, 1.07121, 1.07261],
  [1797588000000.0, 1.0726, 1.07277, 1.06887, 1.06903],
  [1797602400000.0, 1.06904, 1.06928, 1.06694, 1.06885],
  [1797616800000.0, 1.06885, 1.06907, 1.06633, 1.0666],
  [1797804000000.0, 1.06697, 1.06912, 1.06683, 1.06874],
  [1797818400000.0, 1.06876, 1.06882, 1.06763, 1.06853],
  [1797832800000.0, 1.06852, 1.06976, 1.06687, 1.06927],
  [1797847200000.0, 1.06926, 1.07125, 1.06911, 1.07098],
  [1797861600000.0, 1.07097, 1.07181, 1.06909, 1.07011],
  [1797876000000.0, 1.07009, 1.07032, 1.0694, 1.06983],
  [1797890400000.0, 1.06968, 1.07089, 1.06882, 1.06886],
  [1797904800000.0, 1.06887, 1.06918, 1.06827, 1.06864],
  [1797919200000.0, 1.06866, 1.0717, 1.06746, 1.0716],
  [1797933600000.0, 1.0716, 1.07193, 1.06877, 1.0695],
  [1797948000000.0, 1.06948, 1.07144, 1.0692, 1.07022],
  [1797962400000.0, 1.07021, 1.07052, 1.06994, 1.07007],
  [1797976800000.0, 1.06947, 1.07032, 1.06937, 1.06947],
  [1797991200000.0, 1.06946, 1.06964, 1.06756, 1.06775],
  [1798005600000.0, 1.06776, 1.06961, 1.06707, 1.06842],
  [1798020000000.0, 1.06843, 1.06901, 1.06665, 1.0667],
  [1798034400000.0, 1.06671, 1.06778, 1.06633, 1.06752],
  [1798048800000.0, 1.06754, 1.06786, 1.06699, 1.0675],
  [1798063200000.0, 1.06709, 1.06878, 1.06705, 1.06878],
  [1798077600000.0, 1.06877, 1.06938, 1.06816, 1.06872],
  [1798092000000.0, 1.0687, 1.06913, 1.06723, 1.06814],
  [1798106400000.0, 1.06815, 1.07026, 1.06807, 1.07014],
  [1798120800000.0, 1.07015, 1.07172, 1.06982, 1.07083],
  [1798135200000.0, 1.07082, 1.07114, 1.06996, 1.07008],
];
const hi = Math.max(...rows.map((r) => r[2])),
  lo = Math.min(...rows.map((r) => r[3]));
function Bar({
  p,
  up,
  x,
  y,
  h,
  l,
  end,
  w,
}: {
  p: Palette;
  up: boolean;
  x: number;
  y: number;
  h: number;
  l: number;
  end: number;
  w: number;
}) {
  const c = up ? p.up : p.down;
  return (
    <g stroke={c.stroke}>
      <path d={"M" + x + " " + h + "V" + l} />
      <rect
        x={x - w / 2}
        y={Math.min(y, end)}
        width={w}
        height={Math.max(1, Math.abs(y - end))}
        fill={c.fill}
        strokeWidth={p.outlined ? 1 : 0.45}
      />
    </g>
  );
}
function Sample({ p }: { p: Palette }) {
  return (
    <svg
      aria-hidden
      viewBox="0 0 47 29"
      width="47"
      height="29"
      style={{ background: p.paper, borderRadius: 6 }}
    >
      {[
        [1, 21, 10, 27, 13],
        [0, 9, 6, 22, 18],
        [1, 16, 1, 21, 5],
        [0, 6, 3, 18, 14],
      ].map(([up, y, h, l, end], i) => (
        <Bar key={i} p={p} up={!!up} x={i * 11 + 7} y={y} h={h} l={l} end={end} w={6} />
      ))}
    </svg>
  );
}
function Plot({ p, small = false }: { p: Palette; small?: boolean }) {
  const [index, set] = useState(rows.length - 1);
  const row = rows[index],
    height = small ? 192 : 150;
  const y = (price: number) => 10 + ((hi - price) / (hi - lo)) * (height - 20);
  const x = (i: number) => (i + 0.5) * 7;
  return (
    <>
      <svg
        aria-hidden
        viewBox={small ? "0 0 252 192" : "0 0 312 170"}
        preserveAspectRatio="none"
        className="palette-plot"
        onPointerDown={
          small
            ? undefined
            : (e) => {
                const r = e.currentTarget.getBoundingClientRect();
                set(Math.min(35, Math.max(0, Math.floor(((e.clientX - r.left) * 312) / r.width / 7))));
              }
        }
      >
        {[0, 1, 2, 3, 4].map((i) => {
          const price = hi - ((hi - lo) * i) / 4;
          return (
            <g key={i}>
              <path d={"M0 " + y(price) + "H252"} stroke={p.grid} opacity=".65" />
              {!small && (
                <text x="311" y={y(price) + 3} fill={p.axis} textAnchor="end">
                  {price.toFixed(5)}
                </text>
              )}
            </g>
          );
        })}
        {rows.map(([, o, h, l, c], i) => (
          <Bar key={i} p={p} x={x(i)} y={y(o)} end={y(c)} h={y(h)} l={y(l)} w={4.4} up={c >= o} />
        ))}
        {!small &&
          [3, 15, 27].map((i) => (
            <text key={i} fill={p.axis} x={x(i)} y={165} textAnchor="middle">
              {sampleDay(rows[i][0])}
            </text>
          ))}
        {!small && index !== 35 && (
          <path
            d={"M" + x(index) + " 0V150 M0 " + y(row[4]) + "H252"}
            stroke={p.axis}
            strokeDasharray="3 3"
          />
        )}
      </svg>
      {!small && (
        <div className="palette-meta" style={{ color: p.axis }}>
          {displayLocalTime(row[0])}
          <span>收盘</span>
          <b style={{ color: (row[4] >= row[1] ? p.up : p.down).stroke }}>{row[4].toFixed(5)}</b>
        </div>
      )}
    </>
  );
}
export default function CandleSettings({
  open,
  close,
  toggleTheme,
}: {
  open: boolean;
  close(): void;
  toggleTheme(): void;
}) {
  const { settings, change, light, colors } = usePalette();
  const [compare, setCompare] = useState(false);
  const { id, bg, reverse } = settings;
  const heading = (
    <div className="palette-meta">
      <b>EURUSD</b>
      <small>H4</small>
      <span>
        历史样本 · {sampleDay(rows[0][0])} – {sampleDay(rows[rows.length - 1][0])}
      </span>
    </div>
  );
  return (
    <MobileSheet
      title="K 线配色"
      className="palette-sheet"
      open={open}
      onClosed={() => setCompare(false)}
      close={close}
      headerActions={
        <>
          <Button variant="plain" className="palette-compare" onClick={() => setCompare(!compare)}>
            {compare ? <Square /> : <Grid2x2 />}
            {compare ? "单图" : "对比"}
          </Button>
          <HeaderIconButton
            icon={light ? Moon : Sun}
            label={light ? "切换深色模式" : "切换浅色模式"}
            onClick={toggleTheme}
          />
        </>
      }
    >
      <div className="palette-body">
        {compare ? (
          heading
        ) : (
          <div className="palette-hero" style={{ background: colors.paper, color: colors.text }}>
            {heading}
            <Plot p={colors} />
          </div>
        )}
        <RadioGroup
          aria-label="蜡烛样式"
          className={compare ? "palette-grid" : "palette-list"}
          value={id}
          onValueChange={(v) => change({ id: Number(v) })}
        >
          {styles.map((name, i) => {
            const p = palette({ ...settings, id: i }, light);
            return (
              <label
                key={name}
                style={compare ? { background: p.paper, color: p.text } : undefined}
                data-current={i === id}
              >
                <div>
                  {!compare && <Sample p={p} />}
                  {name}
                  <RadioGroupItem variant="row" aria-label={name} value={i} />
                </div>
                {compare && <Plot p={p} small />}
              </label>
            );
          })}
        </RadioGroup>
        <div className="palette-papers" role="group" aria-label="图表背景">
          <div>
            图表背景<small>{compare && !bg ? "各自默认" : colors.paper.toUpperCase()}</small>
          </div>
          {backgrounds.map((name, i) => (
            <Button
              variant="plain"
              key={name}
              type="button"
              aria-pressed={bg === i}
              onClick={() => change({ bg: i })}
            >
              <i style={{ background: papers[i] || "linear-gradient(135deg,#fff 50%,#101317 50%)" }} />
              <span>{name}</span>
            </Button>
          ))}
        </div>
        <label className="palette-invert">
          <ArrowRightLeft size={18} />
          {id < 2 ? "红涨绿跌" : id === 2 ? "反转蓝白涨跌" : "实心阳线 · 空心阴线"}
          <Switch size="lg" checked={reverse} onCheckedChange={(v) => change({ reverse: v })} />
        </label>
        <p>仅调整图表配色，盈亏数字与交易线保持原色</p>
      </div>
    </MobileSheet>
  );
}
