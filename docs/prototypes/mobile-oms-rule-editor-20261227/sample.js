const frames = { M15: 1, M30: 2, H1: 4, H4: 16, D1: 96, W1: 480 };
// One deterministic M15 tape, 60 complete weeks. Prices are integer EURUSD ticks.
function sample() {
  let seed = 19;
  const random = () => (seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 4294967296;
  const data = [];
  const tail = [
    107012, 107085, 107142, 107109, 107225, 107263, 107190, 107098, 107152, 107206, 107119, 107044,
    107003, 106925, 106861, 106901, 106998, 106949, 106919, 106846, 106776, 106812, 106898, 106999,
    107054, 106980, 107016, 106902, 106880, 106991, 107043, 107061, 107016, 106967, 106906, 106946,
    106981, 106892, 106834, 106858, 106791, 106821, 106864, 106834, 106892, 106935, 106884, 106919,
  ];
  const end = Date.UTC(2026, 11, 18, 22) / 1000;
  let p = 107000;
  for (let h = 0; h < 60 * 30; h++) {
    const open = p;
    const k = h - 60 * 30 + tail.length;
    let target =
      k >= 0
        ? tail[k]
        : Math.round(107000 + 700 * Math.sin(h / 48) + 330 * Math.cos(h / 9) + 130 * (random() - 0.5));
    for (let j = 0; j < 16; j++) {
      const t = h * 16 + j,
        v = (j + 1) / 16;
      const close = Math.round(
        open + (target - open) * v + Math.sin(v * Math.PI) * (random() - 0.5) * 50,
      );
      data.push({
        time: end - 60 * 604800 + 172800 + Math.floor(t / 480) * 604800 + (t % 480) * 900,
        open: p,
        close,
        high: Math.max(p, close) + Math.ceil(random() * 17),
        low: Math.min(p, close) - Math.ceil(random() * 18),
      });
      p = close;
    }
  }
  return data;
}
const tape = sample();
const cache = {};
export function candles(f) {
  if (cache[f]) return cache[f];
  const span = frames[f],
    result = [];
  for (let i = 0; i < tape.length; i += span) {
    const batch = tape.slice(i, i + span);
    result.push({
      time: batch[0].time,
      open: batch[0].open,
      close: batch.at(-1).close,
      high: Math.max(...batch.map((b) => b.high)),
      low: Math.min(...batch.map((b) => b.low)),
    });
  }
  return (cache[f] = result);
}
