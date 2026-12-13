# OMS 计划历史集成验收

日期：2026-12-13  
集成基线：`feat/v22` at `63a31c9e`  
实现提交：`726ffd6c`  
迁移图合并：`36b4f30a`

## 结果

- 已实现按计划查看已平仓历史，并保留按订单视图和原历史筛选。计划历史只纳入账户、ticket、品种和开仓时刻均由显式计划证据匹配的记录；未关联和多计划歧义分别计数，字段不完整时隐藏净额。
- 成功命令和明确券商核对事件可建立关联。未知或晚到的桥接回执不建立关联。开仓时间遵循归档规则，持仓/挂单缺少 `open_time` 时使用 `broker_time`。
- 计划历史响应下拉刷新及离线状态；刷新回第一页，分页按计划 ID 去重。计划详情及历史订单之间可在有证据时互相定位。
- 集成最新 `feat/v22` 后发现并修复双迁移 head。`bk66_merge_oms_history_briefing_retirement` 合并简报退役迁移和 OMS 订单关联迁移，当前只有一个 Alembic head。

## 验收证据

- `npm run build`：完整集成构建通过，使用本机只读链接提供许可图表库。Vite 提示现有 mobile 包超过 500 kB。
- `PYTHONPATH=.:backend python -m pytest -q backend/tests/test_trading*.py`：169 passed，6 skipped。
- `MOBILE_PLAN_UI_ONLY=1 node tests/mobile-trading.browser.cjs`：集成版本通过，合成账户和 API 夹具，无交易写入。覆盖 320/375/412px、浅深主题、14/21px 根字号、分页、刷新、离线、详情联动和无横向溢出。
- Ruff、浏览器脚本语法及 `git diff --check` 通过。迁移链读取确认唯一 head 为 `bk66_merge_oms_history_briefing_retirement`。
- 迁移 backfill 在 SQLite 隔离测试中成功。尝试生成全库 Alembic 离线 SQL 时，被既有 `s20_chart_alerts.py` 对 offline mock connection 调用 inspector 的逻辑阻断；尚未在 PostgreSQL 实例实际运行本次迁移。

## 开发实例状态与待完成

- `mw-dev` API 当前由 `mw-more-retirement-20261213` 使用；Web 当前由 `mw-more-record-dedupe-20261213` 使用。两项服务仍在运行，属于独立任务的版本，保留其容器和持久配置。
- 当前主机可用空间 16 GiB，低于仓库开发部署要求的 23 GiB。尚未重建容器或执行开发实例迁移。
- 待活动服务任务完成、构建余量达标后，使用本集成分支构建 API/Web，按现行持久配置定向更新，先执行并核验 `bk65` 与 `bk66`，再检查真实认证接口和手机页面。更新前后核对模拟/实盘权限、已有计划与未决命令。
- 尚未做 MT4 真终端或 Android 真机联验。
