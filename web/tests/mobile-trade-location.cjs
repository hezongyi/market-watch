const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

// Run the actual event locator against the native chart boundary. Both ends of
// a trade must stay visible when the user changes its chart interval.
async function main() {
  let resolution = '60', intervalChanged, range = {from: 0, to: 60000};
  let transientFailures = 0;
  const messages = [], shapes = new Map();
  const subscription = {subscribe() {}, unsubscribe() {}};
  const chart = {
    symbol: () => 'EURUSD', symbolExt: () => ({ticker: 'EURUSD'}),
    resolution: () => resolution, onSymbolChanged: () => subscription,
    onIntervalChanged: () => ({subscribe(_, fn) {intervalChanged = fn;}, unsubscribe() {}}),
    getVisibleRange: () => range, dataReady(callback) {callback?.(); return true;},
    async setVisibleRange(value) {range = value;},
    async createShape(point, options) {
      if (shapes.size===1 && transientFailures===0) {
        transientFailures++;
        throw new Error('Value is null');
      }
      const id = String(shapes.size + 1); shapes.set(id, {point, options}); return id;
    },
    getShapeById(id) {return {setProperties(value) {Object.assign(shapes.get(id).options, value);},
      getPoints() {return [shapes.get(id).point];}, setPoints(points) {shapes.get(id).point = points[0];}};},
    removeEntity(id) {shapes.delete(id);},
  };
  const context = {setTimeout, clearTimeout, setInterval, clearInterval, Date, MWSeries: {same: (a, b) => a === b}};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('../advanced-host/mobile-alert-event.js', 'utf8') + '\nthis.factory = mobileAlertEvent;', context);
  const root = {addEventListener() {}, removeEventListener() {}, querySelectorAll: () => []};
  const runtime = context.factory({activeChart: () => chart}, root, value => messages.push(value),
    () => [[10000], [50000]], (_, target) => ({time: target.anchorMs === 50000000 ? 50000 : 10000}));
  try {
    await runtime.locate({token: 1, eventId: 'trade-test', symbol: 'EURUSD', resolution: '60',
      anchorMs: 10000000, anchorKind: 'intrabar-time', price: '1.1', leftKind: 'price',
      trade: {endMs: 50000000, exit: '1.2', sl: '1.05'}});
    assert.equal(messages.at(-1).status, 'located');
    assert.equal(transientFailures, 1);
    assert.equal(shapes.size, 5, 'transient native failure leaves no duplicate markers');
    resolution = '5'; intervalChanged();
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.equal(messages.at(-1).status, 'located');
    assert(range.from <= 10000 && range.to >= 50000, 'entry AND exit must remain in view after changing timeframe');
    assert.equal(shapes.size, 5);
    console.log('trade location: entry and exit stay visible after timeframe change');
  } finally {runtime.dispose();}
}
main().catch(error => {console.error(error); process.exitCode = 1;});
