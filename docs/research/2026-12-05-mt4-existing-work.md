# MT4 旧工作与当前源码核查记录

日期：2026-12-05。用途：为[手机交易 MVP 方案](../plans/2026-12-05-mt4-mobile-mvp.md)提供可追溯来源；不包含账户明细或凭据。

## 主线与核查范围

- 远端 main：`586d811004cb99ef6d04cbeed032abafec5171ef`；原目录 `/home/quant/repos/market-watch` 的本地 main 仍为 `95bec538`，不能当最新基线。
- 核查：远端 heads、本地 branch/worktree、`git log --all`、stash 结构、相关文档与当前业务源码；没有连接券商或 Windows。
- 最新主线中，`broker_factory/create_order/place_order/OrderSend/partial_close/order_send/execution_plan/trade_plan/trading_plan` 在 `backend/alerts`、`web/src`、`advanced-host` 的检索未发现完整交易链。此为静态检索，非运行验收。
- `briefing_service.py` 已有 Asia/Shanghai 08:00 调度，`briefing_sections.py` 仅注册 daily_change；不等于交易机会扫描。
- `capabilities/registry.py` 当前只有行情、分析、画线和告警 scopes；`mcp/adapter.py` 在事务中执行 write handler，不能把真实券商请求直接放进去。
- `storage.py` 的 Notification 支持可空 signal_id、kind/payload，Outbox 按 notification_id 关联；可扩展交易 kind，无需伪造行情信号。
- `MobileApp.tsx` 当前五项底部导航；`MorePage.tsx` 已有头寸计算入口。`mobile/client/README.md` 明确壳无原生业务数据桥，现有通知路径有白名单。

## 11 月计划分支

worktree `/home/quant/repos/market-watch-trading-plan-20261123`，分支 `docs/trading-plan-monitor-20261123`，HEAD `0847de62eaad80653197eee380b1d6065040099c`，工作区干净。

相对主线 merge-base 只有以下三个新增文档、812 行，没有后端/手机实现：

- `docs/plans/2026-11-23-trading-plan-monitor.md`
- `docs/plans/cases/trading-plan-001-xauusd-breakdown.md`
- `docs/research/2026-11-24-atr-entry-primary-sources.md`

其原目标为计划监控、独立提醒、后补执行与复盘，明确排除账户接入/自动下单。与最新目标冲突的“只提醒/桌面优先”等旧范围不能沿用；来源绑定、版本、无未来数据和原始仓位责任份额继续有用。旧 ATR 0.2 起测默认与当前 0.3 候选规则分别版本化。

## 10 月 MT4 stash

stash：`951e0887`，说明 `On mt4-readonly-validation: baseline-align-20261008T004009Z from feat/mt4-readonly-validation`。
stash 的未跟踪文件提交：`47ecd23b`。主 stash 相对旧基线的已跟踪变化仅 `.gitignore` / README；主要 MT4 产物在该未跟踪文件提交内。

交接时复核：`git stash list` 已为空，但 `951e0887354c7f8b33cfbe9935e2e25721a7e387` 与 `47ecd23b9dcbce56cbd0f0cb0c04b5adcdef50fd` 两个 Git 对象仍可读取。后续按对象 ID 读取，不使用 `stash@{0}`，不据此猜测其他会话做了什么。需要长期保留时先按仓库规则保存必要成果，再进行可能回收不可达对象的清理。

与本任务有关的文件：

| 路径（在该 Git 对象内） | 内容 |
| --- | --- |
| `docs/mt4-trading-integration-plan.md` | 原生图表交易设计，账户/订单/指令、恢复与阶段验收 |
| `docs/mt4-schema-and-bridge-design-20261006.md` | DWX、Windows 主动 WSS、持久日志、身份/世代、unknown 核对、模型及配对设计 |
| `docs/mt4-readonly-validation.md` | 只读探针流程、读取范围及已通过/待证边界 |
| `docs/mt4-d1-terminal-evidence-20261004.md` | 第一份周末静态证据 |
| `docs/mt4-d1-terminal-evidence-20261006.md` | 活跃报价及形成中柱更新证据 |
| `docs/mt4-d1-permission-and-spec-evidence-20261006.md` | 关闭全局/EA 交易许可读数、编译摘要及规格文字补证 |
| `docs/mt4-server-time-research-20261006.md` | 时间 API 及当时尚未核实的 Dukascopy 历史 DST 边界 |
| `adapters/mt4/d1/MW_ReadOnlyProbe.mq4` | 不包含交易/网络调用的证据采集器 |
| `scripts/mt4_readonly_report.py`、`scripts/tests/test_mt4_readonly_report.py` | 离线分析与合成测试 |

只读提取示例，在仓库中执行；不要全量 apply stash：

```bash
git show 47ecd23b:docs/mt4-trading-integration-plan.md
git show 47ecd23b:docs/mt4-schema-and-bridge-design-20261006.md
git show 47ecd23b:adapters/mt4/d1/MW_ReadOnlyProbe.mq4
```

后续实现若需复用，定向导入必要源码/许可/测试并复核当前约定；不复制 stash 中的旧 AGENTS、无关图表材料或私人账户导出。本轮保持 stash 原状。

历史证据支持：当时真实终端为 build 1470、real/USD，三品种准确代码、活跃 Bid/Ask、短尾及形成中柱能读，禁交易读数成功。仍未证明正式 DWX、交易/部分平仓、防重恢复、完整历史 UTC/DST 或当前终端状态。

## 上游重新核查

本轮通过 GitHub API 和固定提交 raw 源码核查：

- [DWX Connect](https://github.com/darwinex/dwxconnect)：未归档；BSD-3-Clause；最新默认分支提交 `ca43c7ba5c0a4dcc5d7906e68f64f5e5be56b142`，提交日期 2025-05-25。
- [MT4 EA 固定源码](https://github.com/darwinex/dwxconnect/blob/ca43c7ba5c0a4dcc5d7906e68f64f5e5be56b142/mql/DWX_Server_MT4.mq4)：已有 OrderSend/Modify/Close/Delete；`ResetCommandIDs` 重置内存中的最近 1000 个 ID。
- [Python 固定源码](https://github.com/darwinex/dwxconnect/blob/ca43c7ba5c0a4dcc5d7906e68f64f5e5be56b142/python/api/dwx_client.py)：command_id 按 100000 取模，初始化有 reset；modify_order 的省略参数默认为 0，发送后不等于券商成功。
- [许可](https://github.com/darwinex/dwxconnect/blob/ca43c7ba5c0a4dcc5d7906e68f64f5e5be56b142/LICENSE)：再分发须保留版权、条款及免责声明。

因此沿用 DWX 作为有限终端基础，增加项目级持久请求/回执、防重、字段保留及核对；不将原版默认行为视为满足当前可靠交易要求。

## 外部需求来源

- `/tmp/market-watch-trading-handoff-20261205.md`：本轮用户提供的交接。
- `/home/quant/repos/.reports/trading-workflow-20261205/execution-priority.md`：主需求与人工过渡方式。
- `docs/mt4-live-trading-bridge-research.md`：已在主线的桥接研究。
- `docs/plans/2026-11-17-mobile-position-calculator.md`：手算范围及简化精度约定，不能直接作为下单规格。
- 本仓库 `AGENTS.md`，以及本机 `market-watch-mobile-ui` / `codebase-design` 技能；业务需求和本次用户授权优先于历史设计。

本轮未读取或复制原始私人交易笔记、账户 JSONL、密码或 token；没有运行终端探针、模拟订单或生产操作。
