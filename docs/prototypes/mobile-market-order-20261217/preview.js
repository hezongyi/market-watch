// Interactive, non-trading preview of the approved A layout.
const instruments = {
  EURUSD: { bid: 1.07394, spread: 0.00012, decimals: 5, pipDecimals: 4, pip: 0.0001, pipValue: 10 },
  XAUUSD: { bid: 2345.670, spread: 0.250, decimals: 3, pipDecimals: 2, pip: 0.01, pipValue: 1 },
  USDCAD: { bid: 1.36245, spread: 0.00025, decimals: 5, pipDecimals: 4, pip: 0.0001, pipValue: 7.35 },
};
const accountRisk = 24;
const accountRiskLimit = 50;
const lotStep = 0.01;
const app = document.querySelector("#app");
let symbol = "EURUSD";
let side = "sell";
let bid = instruments[symbol].bid;
let activePreset = { stop: 20, reward: 2 };
let simulatedOrderState = "ready";
let simulatedFillTimer;
const pipFormat = value => `${value.toFixed(1)} pip`;

function formatQuote(value, instrument) {
  const [whole, fraction] = value.toFixed(instrument.decimals).split(".");
  const pipStart = Math.max(0, instrument.pipDecimals - 2);
  const major = fraction.slice(0, pipStart);
  const pipDigits = fraction.slice(pipStart, instrument.pipDecimals);
  const pipette = fraction.slice(instrument.pipDecimals);
  const markup = `<span class="quote-major">${whole}${major ? `.${major}` : ""}</span>`
    + `<span class="quote-pips">${pipDigits}</span>`
    + (pipette ? `<sup>${pipette}</sup>` : "");
  return { markup, text: value.toFixed(instrument.decimals) };
}

function currentPrices() {
  const instrument = instruments[symbol];
  return { bid, ask: bid + instrument.spread };
}

function applyPreset(stopPips, rewardMultiple) {
  const instrument = instruments[symbol];
  const { bid: currentBid, ask } = currentPrices();
  const entry = side === "buy" ? ask : currentBid;
  const direction = side === "buy" ? 1 : -1;
  const stopDistance = stopPips * instrument.pip;
  const rewardDistance = stopDistance * rewardMultiple;
  document.querySelector("#sl").value = (entry - direction * stopDistance).toFixed(instrument.decimals);
  document.querySelector("#tp").value = (entry + direction * rewardDistance).toFixed(instrument.decimals);
  activePreset = { stop: stopPips, reward: rewardMultiple };
  document.querySelectorAll(".preset-list button").forEach(button => {
    button.setAttribute("aria-pressed", String(Number(button.dataset.stop) === stopPips && Number(button.dataset.r) === rewardMultiple));
  });
}

function updateSymbolMenu() {
  document.querySelector("#symbol").innerHTML = `${symbol} <span>⌄</span>`;
  document.querySelectorAll(".symbol-menu [data-symbol]").forEach(button => {
    button.setAttribute("aria-selected", String(button.dataset.symbol === symbol));
  });
}

function update() {
  const instrument = instruments[symbol];
  const { bid: currentBid, ask } = currentPrices();
  const bidDisplay = formatQuote(currentBid, instrument);
  const askDisplay = formatQuote(ask, instrument);
  document.querySelector("#bid").innerHTML = bidDisplay.markup;
  document.querySelector("#bid").setAttribute("aria-label", bidDisplay.text);
  document.querySelector("#ask").innerHTML = askDisplay.markup;
  document.querySelector("#ask").setAttribute("aria-label", askDisplay.text);
  document.querySelector("#spread").textContent = pipFormat(instrument.spread / instrument.pip);
  document.querySelectorAll(".quote-side").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.side === side)));

  const entry = side === "buy" ? ask : currentBid;
  const sign = side === "buy" ? 1 : -1;
  const sl = Number(document.querySelector("#sl").value);
  const tp = Number(document.querySelector("#tp").value);
  const allowed = Number(document.querySelector("#risk").value);
  const riskPips = sign * (entry - sl) / instrument.pip;
  const error = document.querySelector("#error");
  const submit = document.querySelector("#submit");
  const projectedRiskNode = document.querySelector("#projected-risk");

  if (!(allowed > 0) || !(riskPips > 0)) {
    error.hidden = false;
    error.textContent = allowed > 0 ? "止损应设置在当前价格的风险侧" : "请输入大于 0 的允许亏损金额";
    document.querySelector("#lots").innerHTML = "— <i>手</i>";
    document.querySelector("#risk-out").innerHTML = "— <i>USD</i>";
    document.querySelector("#sl-pips").textContent = "—";
    document.querySelector("#tp-detail").hidden = true;
    document.querySelector("#profit-detail").hidden = true;
    document.querySelector("#r-detail").hidden = true;
    submit.disabled = true;
    return;
  }

  const lots = Math.floor((allowed / (riskPips * instrument.pipValue)) / lotStep) * lotStep;
  const loss = lots * riskPips * instrument.pipValue;
  const projectedRisk = accountRisk + loss;
  document.querySelector("#lots").innerHTML = `${lots.toFixed(2)} <i>手</i>`;
  document.querySelector("#risk-out").innerHTML = `${loss.toFixed(2)} <i>USD</i>`;
  document.querySelector("#sl-pips").textContent = pipFormat(riskPips);
  document.querySelector("#current-risk").textContent = accountRisk.toFixed(2);
  projectedRiskNode.textContent = projectedRisk.toFixed(2);
  document.querySelector("#risk-track-fill").style.width = `${Math.min(projectedRisk / accountRiskLimit * 100, 100)}%`;
  document.querySelector(".account-risk").dataset.overLimit = String(projectedRisk > accountRiskLimit);
  submit.textContent = simulatedOrderState === "filled" ? "开始下一笔" : `${side === "buy" ? "买入" : "卖出"} ${lots.toFixed(2)} 手`;
  submit.disabled = lots < lotStep || projectedRisk > accountRiskLimit || simulatedOrderState === "pending";
  error.hidden = projectedRisk <= accountRiskLimit;
  if (projectedRisk > accountRiskLimit) error.textContent = "下单后将超过账户风险上限";

  const rewardPips = sign * (tp - entry) / instrument.pip;
  const hasTp = Number.isFinite(tp) && tp > 0;
  document.querySelector("#tp-detail").hidden = !hasTp;
  document.querySelector("#profit-detail").hidden = !hasTp;
  document.querySelector("#r-detail").hidden = !hasTp;
  if (hasTp) {
    document.querySelector("#tp-pips").textContent = pipFormat(rewardPips);
    const profit = lots * rewardPips * instrument.pipValue;
    document.querySelector("#profit").textContent = `${profit.toFixed(2)} USD`;
    document.querySelector("#r-value").textContent = `${(profit / loss).toFixed(1)}R`;
    if (!(rewardPips > 0)) {
      error.hidden = false;
      error.textContent = "止盈应设置在当前价格的盈利侧";
      submit.disabled = true;
    }
  }
}

function setSymbol(nextSymbol) {
  symbol = nextSymbol;
  bid = instruments[symbol].bid;
  document.querySelector("#symbol-menu").hidden = true;
  document.querySelector("#symbol").setAttribute("aria-expanded", "false");
  updateSymbolMenu();
  if (activePreset) applyPreset(activePreset.stop, activePreset.reward);
  update();
}

document.querySelector("#symbol").addEventListener("click", () => {
  const menu = document.querySelector("#symbol-menu");
  menu.hidden = !menu.hidden;
  document.querySelector("#symbol").setAttribute("aria-expanded", String(!menu.hidden));
});
document.querySelectorAll(".symbol-menu [data-symbol]").forEach(button => button.addEventListener("click", () => setSymbol(button.dataset.symbol)));
document.querySelectorAll(".quote-side").forEach(button => button.addEventListener("click", () => {
  side = button.dataset.side;
  if (activePreset) applyPreset(activePreset.stop, activePreset.reward);
  update();
}));
document.querySelectorAll(".preset-list button").forEach(button => button.addEventListener("click", () => {
  applyPreset(Number(button.dataset.stop), Number(button.dataset.r));
  update();
}));
document.querySelectorAll("#sl, #tp").forEach(input => input.addEventListener("input", () => {
  activePreset = null;
  document.querySelectorAll(".preset-list button").forEach(button => button.setAttribute("aria-pressed", "false"));
  update();
}));
document.querySelector("#risk").addEventListener("input", update);
document.querySelector("#submit").addEventListener("click", () => {
  if (simulatedOrderState === "filled") {
    simulatedOrderState = "ready";
    document.querySelector("#execution-status").hidden = true;
    document.querySelector("#submit-note").textContent = "点击后直接提交市价指令 · 仅为交互预览";
    update();
    return;
  }
  if (simulatedOrderState !== "ready") return;

  simulatedOrderState = "pending";
  const status = document.querySelector("#execution-status");
  status.hidden = false;
  status.dataset.state = "pending";
  status.textContent = "正在等待券商回执…";
  document.querySelector("#submit-note").textContent = "预览会模拟回执，不会发送真实订单";
  update();
  simulatedFillTimer = setTimeout(() => {
    simulatedOrderState = "filled";
    const { bid: fillBid, ask: fillAsk } = currentPrices();
    const fillPrice = side === "buy" ? fillAsk : fillBid;
    const actualLots = document.querySelector("#lots").textContent.trim();
    status.dataset.state = "filled";
    status.innerHTML = `<strong>模拟成交</strong><span>${symbol} · ${side === "buy" ? "买入" : "卖出"} ${actualLots} · 成交价 ${fillPrice.toFixed(instruments[symbol].decimals)}</span>`;
    document.querySelector("#submit").textContent = "开始下一笔";
    document.querySelector("#submit").disabled = false;
    document.querySelector("#submit-note").textContent = "模拟结果仅供查看，不会发送真实订单";
  }, 850);
});
setInterval(() => {
  const instrument = instruments[symbol];
  bid += (Math.random() - 0.5) * instrument.pip * 0.2;
  bid = Number(bid.toFixed(instrument.decimals));
  update();
}, 1400);
updateSymbolMenu();
applyPreset(20, 2);
update();
