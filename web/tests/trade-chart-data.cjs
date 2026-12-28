const assert = require("node:assert/strict");
const { buildSync } = require("esbuild");
const path = require("node:path");
const js = buildSync({
  entryPoints: [path.resolve(__dirname, "../src/mobile/trading/chartData.ts")],
  bundle: true,
  platform: "node",
  write: false,
  format: "cjs",
}).outputFiles[0].text;
const chart = {};
new Function("module", js)(chart);
const { tickPrice, validBars, signature } = chart.exports;
for (const [raw, tick, delta, expected] of [
  ["1.069395", "0.000010000", 0, "1.06940"],
  ["1.06940", "0.00001", -1, "1.06939"],
  ["1.29874", "0.00001", 1, "1.29875"],
  ["2345.675", "0.05", 0, "2345.70"],
  ["2345.67499", "0.05", 0, "2345.65"],
  ["80520.025", "0.01", 0, "80520.03"],
  ["0.01", "0.01", -1, ""],
  ["1", "0", 0, ""],
  ["NaN", "1", 0, ""],
  ["100", "", 0, ""],
])
  assert.equal(tickPrice(raw, tick, delta), expected);
const b = { start: 1000, end: 2000, high: "1.3", open: "1.1", close: "1.2", low: "1.05" };
assert(validBars([b, { ...b, start: 6000, end: 7000 }]));
assert(!validBars([b, b]));
assert(!validBars([{ ...b, high: "1.1" }]));
assert(!validBars([{ ...b, low: "NaN" }]));
assert.notEqual(signature(b), signature({ ...b, high: "1.35" }));
console.log("Chart price ticks, D1 gaps, OHLC and revision checks passed");
const confirmed = { ...b, source_confirmed: true };
assert(chart.exports.selectableBar(confirmed));
for (const patch of [{session_conflict:true},{time_closed:false},{source_confirmed:false},{end:Date.now()+60000},{high:"0"}])
  assert(!chart.exports.selectableBar({...confirmed,...patch}));
const {acceptsPick,trendConflict}=chart.exports;
const pick={context:"demo-v1",field:"sl",mode:"high",price:"1.30",bar:confirmed};
assert(acceptsPick(pick,"demo-v1","0.01",[confirmed]));
assert(!acceptsPick(pick,"demo-v2","0.01",[confirmed]));
assert(!acceptsPick(pick,"demo-v1","0.01",[{...confirmed,high:"1.4"}]));
assert(!acceptsPick({...pick,price:"1.31"},"demo-v1","0.01",[confirmed]));
const trendRows=[confirmed,{...confirmed,start:3000,end:4000,session_conflict:true},{...confirmed,start:6000,end:7000}];
assert(trendConflict(trendRows,1000));
assert(!trendConflict(trendRows,6000));

const entry=(p,series=[confirmed])=>chart.exports.acceptsEntryPick(p,"demo-v1","0.01",series,"H4","source-1");
assert(entry({...pick,viewFrame:"H4"}));
assert(!entry({...pick,viewFrame:"D1"}));
const verified={frame:"D1",revision:"source-1",bar:confirmed};
const foreign={...pick,viewFrame:"D1",verified};
assert(entry(foreign));
for(const change of [{revision:"source-2"},{frame:"H4"},{bar:{...confirmed,time_closed:false}},{bar:{...confirmed,close:"1.21"}}]){
  assert(!entry({...foreign,verified:{...verified,...change}}));
}
assert(!entry(foreign,[]));
assert(!entry({...pick,viewFrame:"H4"},[trendRows[2]]));
assert(entry({...pick,viewFrame:"H4",verified:{...verified,frame:"H4"}},[trendRows[2]]));
console.log("Entry chart rejects unverified cross-frame, stale, revised and historical picks");

const {refreshEntryWindow}=chart.exports;
const rows=[b,{...b,start:2000,end:3000}];
const nextBar={...b,start:3000,end:4000};
assert.equal(refreshEntryWindow(rows,[rows[1]]),rows);
assert.deepEqual(refreshEntryWindow(rows,[rows[1],nextBar]),[...rows,nextBar]);
assert.equal(refreshEntryWindow(rows,[nextBar]),undefined);
assert.equal(refreshEntryWindow(rows,[b]),undefined);
assert.equal(refreshEntryWindow(rows,[]),undefined);
assert.equal(refreshEntryWindow(rows,[{...rows[1],high:"1.4"}])[1].high,"1.4");
console.log('Entry chart incremental overlap, stale tail and revision checks passed');

for(const [symbol,high,tick,display,increment] of [
  ['EURUSD','1.075286','0.00001','1.07529','1.07530'],
  ['XAUUSD','2345.675','0.05','2345.70','2345.75'],
  ['BTCUSD','80520.025','0.01','80520.03','80520.04'],
]){
  const bar={...confirmed,high,open:String(+high-0.02),close:String(+high-0.01),low:String(+high-0.03)};
  const price=tickPrice(high,tick);
  assert.equal(price,display,symbol);
  const proof={frame:'H1',revision:'rev',bar};
  const selection={...pick,context:symbol,bar,price,viewFrame:'H1',verified:proof};
  const accept=p=>chart.exports.acceptsEntryPick(p,symbol,tick,[bar],'H4','rev');
  assert(accept(selection));
  assert.equal(tickPrice(price,tick,1),increment);
  assert(!accept({...selection,price:increment}));
  assert(accept({...selection,mode:'cursor',price:increment}));
}
console.log('EURUSD, XAUUSD and BTCUSD tick display, OHLC and manual pick validation passed');

const lineRows = [
  {...confirmed,complete:true},
  {...confirmed,start:3000,end:4000,complete:true},
  {...confirmed,start:6000,end:7000,complete:true},
];
const A = {start:1000,field:"low",price:"1.05"};
const B = {start:3000,field:"price",price:"1.20"};
const {lineProblem,anchorPrice} = chart.exports;
assert.equal(anchorPrice("1.2000","0.05"),"1.20");
for(const input of ["1.229", "1.21", "0", "1e2", "-1", "NaN", ".01", "1.12345678901"])
  assert.equal(anchorPrice(input,"0.05"),"");
assert.equal(lineProblem(lineRows,[A,B],"0.01"),"");
for(const pair of [[A,A],[B,A],[{...A,price:"1.07"},B],[A,{...B,price:"0.001"}]]){
  assert(lineProblem(lineRows,pair,"0.01"));
}
const sparseRows = lineRows.map((b,i)=>({...b,start:i*14400000,end:(i+1)*14400000,
  complete:false,time_closed:true,observed_minutes:91}));
const sparsePair = [A,B].map((p,i)=>({...p,start:sparseRows[i].start}));
assert.equal(lineProblem(sparseRows,sparsePair,"0.01"),"");
for(const change of [{observed_minutes:0},{time_closed:false},{session_conflict:true},{source_confirmed:false}]){
  assert(lineProblem([...sparseRows.slice(0,2),{...sparseRows[2],...change}],sparsePair,"0.01"));
}
for(const change of [{complete:false},{complete:undefined},{session_conflict:true},{source_confirmed:false}]){
  assert(lineProblem([...lineRows.slice(0,2),{...lineRows[2],...change}],[A,B],"0.01"));
}
assert(lineProblem(lineRows,[A,B],"0.01",[signature({...lineRows[0],close:"1.25"})]));
console.log("Trend anchors require two ordered, exact, confirmed prices on the same revision");

// Live preview must not modify the confirmed series or make a forming bar pickable.
{
  const { withStopCandle, selectableBar } = chart.exports;
  const history = [confirmed];
  const stop = { ...b, start: 2000, end: 3000 };
  const display = withStopCandle(history, stop);
  assert.equal(history.length, 1);
  assert.equal(display.length, 2);
  assert.equal(display[1].high, stop.high);
  const { stopReference } = chart.exports;
  assert.equal(stopReference(display, stop, "sell"), stop.start);
  assert.equal(stopReference(display, {...stop, high:"1.31"}, "sell"), undefined);
  assert.equal(stopReference(display, {...stop, low:"1.01"}, "buy"), undefined);
  assert.equal(stopReference(display, {...stop,end:4000}, "buy"), undefined);
  assert.equal(selectableBar(display[1]), false);
  assert.equal(withStopCandle(display, stop), display);
  for (const patch of [{start:1000}, {open:undefined}, {low:"0"}, {close:"9"}, {session_conflict:true}])
    assert.equal(withStopCandle(history, {...stop,...patch}), history);
}
