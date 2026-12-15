# OMS 计划历史集成验收

日期：2026-12-13  
集成基线：`feat/v22` at `63a31c9e`  
实现提交：`726ffd6c`  
迁移图合并：`36b4f30a`

## 结果

- 已实现按计划查看已平仓历史，并保留按订单视图和原历史筛选。计划历史只纳入账户、ticket、品种和开仓时刻均由显式计划证据匹配的记录；未关联和多计划歧义分别计数，字段不完整时隐藏净额。
- 成功命令和明确券商核对事件可建立关联。未知或晚到的桥接回执不建立关联。开仓时间遵循归档规则，持仓/挂单缺少 `open_time` 时使用 `broker_time`。
- 计划历史响应下拉刷新及离线状态；刷新回第一页，分页按计划 ID 去重。计划详情及历史订单之间可在有证据时互相定位。
- 集成最新 `feat/v22` 后发现并修复双迁移 head。`bk66_oms_plan_history_merge` 合并简报退役迁移和 OMS 订单关联迁移，当前只有一个 Alembic head。

## 验收证据

- `npm run build`：完整集成构建通过，使用本机只读链接提供许可图表库。Vite 提示现有 mobile 包超过 500 kB。
- `PYTHONPATH=.:backend python -m pytest -q backend/tests/test_trading*.py`：169 passed，6 skipped。
- `MOBILE_PLAN_UI_ONLY=1 node tests/mobile-trading.browser.cjs`：集成版本通过，合成账户和 API 夹具，无交易写入。覆盖 320/375/412px、浅深主题、14/21px 根字号、分页、刷新、离线、详情联动和无横向溢出。
- Ruff、浏览器脚本语法及 `git diff --check` 通过。迁移链读取确认唯一 head 为 `bk66_oms_plan_history_merge`。
- 迁移 backfill 在 SQLite 隔离测试中成功。全库 Alembic 离线 SQL 仍受既有 `s20_chart_alerts.py` 对 offline mock connection 调用 inspector 的逻辑阻断；开发 PostgreSQL 实例上的真实迁移已成功执行并核对版本。

## 开发实例部署与验收

- 按用户指示未进行数据库备份。先停止写入服务，再手动执行迁移并启动服务，没有调用 `mw-dev migrate` 默认备份路径。
- `mw-dev` 已部署 Web `market-watch-web:oms-plan-history-dev-20261213`、API 和 worker `market-watch-api:oms-plan-history-dev-r2-20261213`。API healthy，market-runtime、data-worker、notification-worker、trading-worker 均运行；迁移容器退出码为 0。容器镜像标签及运行配置已核对。
- 开发数据库当前 Alembic 版本为唯一 head `bk66_oms_plan_history_merge`。部署前后只读检查账户、计划和未决命令；账户执行权限未修改，未创建或提交任何交易订单。
- 使用真实登录会话读取计划历史 API：模拟账户返回 9 个计划，覆盖 14 笔平仓订单，其中 13 笔有明确关联、1 笔未关联、0 笔歧义；8 个归档账户均返回成功，未关联记录如实计入覆盖数，没有伪造计划归属。
- 在 375×812 Chromium 手机视口登录并打开 `/m/trading`，切换「历史 → 按计划」。真实页面加载计划历史列表和覆盖说明，发出成功的 `/api/trading/history/plans` 请求；浏览器无页面异常，页面宽度无横向溢出。截图保存在 `/tmp/oms-plan-history-dev-live-375.png`。证据来自开发域名 `https://quant.kookvv.com:8443/m/trading`。
- 内网直连 `18443` 的手机专用 TLS 证书已于 2026-12-11 过期，因此不把该入口作为有效 HTTPS 验收证据；使用证书有效的开发域名完成本次浏览器和 API 验收。手机真机及 MT4 真终端联验仍未完成。
