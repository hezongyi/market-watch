# v2.3.0 计划详情整页化验收记录

基线为 `v2.3.0` / `8036a5f77e980390bbcdcfc7c2561f22f92b7433`。验证在独立 worktree `feat/v23-plan-full-page` 完成。该分支已 rebase 到 `6887b1c7`，实现提交为 `0f74d355`。未部署开发实例，未合并。

## 浏览器验收

- `node tests/mobile-trading.browser.cjs` 通过。输出 `Archive chart fallback passed`，生成 86 张默认流程截图。
- `MOBILE_PLAN_UI_ONLY=1 MOBILE_PARITY=1 node tests/mobile-trading.browser.cjs` 通过。输出 `Mobile trading plan UI and linked history acceptance passed`，生成 188 张 320/375/412px、浅色/深色、14/21px 截图。
- `MOBILE_AMENDMENT_ONLY=1 node tests/mobile-trading.browser.cjs` 通过。输出 `Mobile amendment passed`。
- `MOBILE_AMENDMENT_ONLY=1 MOBILE_AMENDMENT_CONFLICT=1 node tests/mobile-trading.browser.cjs` 通过。输出 `Mobile recovered amendment conflict passed`。
- `MOBILE_TRANSFER_ONLY=1 MOBILE_OVERVIEW_ONLY=1 node tests/mobile-trading.browser.cjs` 通过。输出 `Plan overview passed`。
- `MOBILE_SCALE_ONLY=1 MOBILE_OVERVIEW_ONLY=1 node tests/mobile-trading.browser.cjs` 通过。输出 `Plan overview passed`。
- `MOBILE_RELEASE_ONLY=1 node tests/mobile-trading.browser.cjs` 通过。输出 `Mobile release passed`。

整页截图目录为 `/tmp/mw-plan-final-parity-2`，默认流程截图目录为 `/tmp/mw-plan-final-default-3`。另以 `MOBILE_TRANSFER_ONLY=1 MOBILE_OVERVIEW_ONLY=1 MOBILE_PARITY=1` 重跑 A/B/C 场景，输出 `/tmp/mw-plan-final-abc-3`，生成 132 张截图，包含主详情、过程记录、管理持仓、执行依据和订单详情的三种宽度、两种主题及两种字号。抽查了主详情、过程记录、管理持仓、执行依据、计划列表、历史页和深色大字号页面，未发现横向溢出。

## 构建和后端检查

- `npm run build:ui` 通过，TypeScript、Vite 和 data-center 构建完成。Vite 仍报告既有 mobile bundle 大于 500 kB 的提示。
- `PYTHONPATH=.:backend pytest -q backend/tests/test_trading_*.py backend/tests/test_equity_risk.py` 通过，393 passed、15 skipped。新增保护证据专项包含在全量结果内。
- `ruff check backend/alerts/trading backend/tests/test_trading_candle_capture.py` 通过。
- `git diff --check` 通过。

Android 真机未在此 worktree 验收，当前没有连接设备。模拟账户夹具只做浏览器和后端模拟验证，不发送真实订单。
