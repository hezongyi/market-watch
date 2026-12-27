// Local, read-only evidence. Inputs are private recorded /charts/data responses.
const fs = require("node:fs"),
  path = require("node:path"),
  vm = require("node:vm"),
  assert = require("node:assert/strict");
const dir = process.env.MOBILE_INDICATOR_SAMPLES;
if (!dir)
  throw Error("Set MOBILE_INDICATOR_SAMPLES to the local response directory");
const read = (file) => JSON.parse(fs.readFileSync(path.join(dir, file)));
const { cat } = read("sample.json");
const context = vm.createContext({});
for (const name of [
  "indicator-coordinator",
  "paio-display",
  "nr-breakout-display",
])
  vm.runInContext(
    fs.readFileSync("../advanced-host/" + name + ".js", "utf8"),
    context,
  );
const { buildSync } = require("esbuild");
const js = buildSync({
  entryPoints: ["src/mobile/light/indicators.ts"],
  bundle: true,
  platform: "node",
  external: ["mw-chart:*"],
  write: false,
  format: "cjs",
}).outputFiles[0].text;
const mod = {};
new Function("module", "require", "location", "addEventListener", js)(
  mod,
  (name) => (name.startsWith("mw-chart:") ? context : require(name)),
  new URL("http://localhost"),
  () => {},
);
const results = [];
for (const [name, meta] of Object.entries(cat)) {
  const pair = [];
  for (const variant of ["std", "alt"]) {
    const { bars, result } = read(variant + "-" + name + ".json");
    assert.equal(result.name, name);
    assert.equal(result.calculation.status, "complete");
    assert.equal(result.calculation.input_policy, "observed_display_v1");
    assert.equal(result.version, meta.version);
    const inputs = Array.isArray(meta.display_inputs)
      ? Object.fromEntries(meta.display_inputs.map((r) => [r.id, r.default]))
      : meta.display_inputs || {};
    const projected = mod.exports.projectStudy(
      { name, id: "test", params: result.params, inputs },
      cat,
      { parts: [{ bars, result }] },
    );
    const native = context.chartIndicatorRows(
      result,
      { bars },
      meta,
      result.params,
      inputs,
      (b) => b.start,
    );
    const equal = (a, b) =>
      assert.deepEqual(
        JSON.parse(JSON.stringify(a)),
        JSON.parse(JSON.stringify(b)),
      );
    equal(projected.rows, native.rows);
    equal(projected.offsets, native.offsets);
    assert.equal(projected.rows.length, bars.length);
    let count = 0;
    if (name === "PAIO_V1") {
      const objects = (p) =>
        Array.from(context.paioObjects(p, inputs, {}).entries());
      equal(objects(projected.presentation), objects(result.presentation));
      count = objects(result.presentation).length;
    } else if (name === "NR4_NR7_BREAKOUT_V1") {
      const objects = (r) =>
        Array.from(context.nrBreakoutObjects(r, inputs).entries());
      equal(objects(projected.rows), objects(native.rows));
      count = objects(projected.rows).length;
    } else if (result.presentation) {
      equal(projected.presentation, result.presentation);
      count =
        (result.presentation.labels?.length || 0) +
        (result.presentation.boxes?.length || 0) +
        Object.values(result.presentation.current || {}).filter(Boolean).length;
    }
    if (variant === "std") assert.deepEqual(result.params, meta.params);
    else assert.notDeepEqual(result.params, meta.params);
    pair.push({
      count,
      rows: bars.length,
      nonempty: projected.rows.filter((r) => r.valid.some(Boolean)).length,
      params: result.params,
    });
  }
  results.push({
    name,
    pane: meta.pane,
    series: meta.series.map((s) => s.key),
    profile: meta.render_profile || "generic",
    pair,
  });
}
assert.equal(results.length, 13);
console.log(JSON.stringify(results));
