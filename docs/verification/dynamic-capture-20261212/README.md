# 动态 K 线捕捉开发实例验收

## 2026-12-12 持仓托管版

以本地 v2.1.5 为基线，先接入 0e5d5eb0（此前独立工作树的手机与历史盈亏改动），再将捕捉计划变基为 347df0d5。range-diff 补丁等价。远端 SSH 查询中断，未推送。

Ubuntu Docker mw-dev 已更新 api、trading-worker 到 market-watch-api:oms-care-inc-20261212，web 到 market-watch-web:oms-care-20261212。增量镜像基于前一节所述的动态捕捉基线，覆盖整个 trading 包。无数据库迁移。回退可将三个镜像恢复为下一节所列值并按原 Compose 配置定向重建。启动入口仍使用 mw-dev。

- 后端交易测试 153 项通过，含隔离 PostgreSQL 和持仓换票、附加管理、手工变更阻断。
- Chromium 完整移动交易回归、MOBILE_CAPTURE_ONLY 和 MOBILE_MANAGE_ONLY 专项通过。使用测试快照，未创建券商订单。
- 交易入口、ready、旧版手机脚本、Android 更新清单 HTTP 200。两账户快照持续更新，实盘禁用。周末无新报价，未验证开市成交、实际隔夜、Android 真机。

## 2026-12-12 值守版更新

Ubuntu Docker `mw-dev` 已定向更新 API、交易 worker 和手机 Web。入口 [交易](https://quant.kookvv.com:8443/m/trading)。服务状态、启停分别使用 `mw-dev status`、`mw-dev up`、`mw-dev stop`。

- 后端 `market-watch-api:oms-watch-inc-20261212`。常规镜像依赖下载过慢，使用上次部署的同基线镜像与本次 trading 包增量构建。Web `market-watch-web:oms-watch-20261212` 使用本地许可图表库，保留下载目录和上一版页面资源。无数据库迁移。
- Windows `win-think` 仅更新 Demo 的 MT4 EA 1.105 与 Python 文件桥接。MetaEditor 编译 0 错误、0 警告。保留现场 Python 的 Demo 限定。重启 Demo 任务后收到 `pending_expiry_v1=true` 与新快照。实盘没有更新，后端仍禁用实盘交易。
- 运行时模拟账户和实盘账户刷新正常。EURUSD、USDCAD、XAUUSD 均有可绑定的 ny17 行情。EURUSD 的 16 根已确认 H4、D1 历史在共享指标任务预热后给出 ATR14 约 0.00309288、0.00704043。
- 后端交易套件 149 项通过，包含 3 项独立 PostgreSQL 14.24 专项。追加 24 小时快进回放 1 项通过，按 6 个 H4 周期推进、重新加载持久状态、到期时模拟离线、恢复后只撤一次并等待确认。共 150 项。Ruff 通过。
- 最终 Web 构建的 Chromium 手机交易回归和 `MOBILE_CAPTURE_ONLY=1` 专项通过。模拟接口下验证保存、预检、批准、激活且无直接下单。开发站点 ready、手机入口、旧脚本、Android 更新清单 HTTP 200。未做 Android 真机操作。
- 本次未创建券商订单。周末无新鲜报价，仍需开市验证 Demo 券商是否接受原生到期时间、换单和成交保护回执，以及实际跨夜运行。启用必须经手机批准。触发柱保护后默认保留止损并由用户决定退出，不自行设定获利平仓条件。
- 回退须先核实无在管计划和未决指令。持久 launcher 的 api 和 trading-worker 恢复 `market-watch-api:dynamic-capture-mwdev-20261212`，web 恢复 `market-watch-web:archive-pnl-20261211`，使用同一 Compose 配置定向重建三个服务。旧后端不接受新增快照字段，需先将 Demo EA 和文件桥接同步恢复到前版。

## 上一版部署记录

日期：2026-12-12 UTC。候选源码基于 `v2.1.5` / `aa709374b31df44c5c179c7246bdb38bd36ce52a`，集成动态捕捉实现。候选 API 镜像 `sha256:4e5292af61c5187e0e61a18493939bd78e2105594d38468b3c22a7f6a68ca0b6`，构建任务 `mw-dynamic-capture-mwdev-20261212`。

## 持久开发实例

- 已部署到 Ubuntu Docker `mw-dev`，用户入口 `https://quant.kookvv.com:8443/m/`。
- 只更新 `api` 与 `trading-worker`，两者使用候选镜像；Web、market-runtime、data-worker、notification-worker、TLS、ntfy 保持原镜像。持久 launcher 仅更新 API/worker 的 image 字段。
- API 与交易 worker 均运行，API health 为 healthy。`GET https://quant.kookvv.com:8443/readyz` 返回 200，手机入口 `/m/` 返回 200。
- 开发 PostgreSQL 为 14.24，Alembic 数据库版本与候选 head 一致：`bj63_order_archive`。本次没有数据库迁移。
- 初次 Compose 输出报告了既有停止状态的 `mw-dev-frontend-1` orphan；未使用 `--remove-orphans`，容器保留。

## API、MCP 和 worker 验收

- MCP bearer 认证下 `tools/list` 返回 200，列出 14 个工具，包含现有账户归档/权益工具；`trading_save_plan` schema 可发现 `candle_capture_v1`、H4/D1、`max_chase_atr`。短期验证凭据已撤销。
- `trading_management` worker 心跳为 `idle`，读取时年龄约 4.6 秒且无错误。Idle 表示 worker 正常巡检而没有需要处理的动态捕捉计划，不是计划执行结果。
- `mw-dev` 中未创建新的计划或券商命令；未连接 MT4、未提交订单。
- 候选分支上的交易/MCP/归档回归为 131 passed、3 skipped；捕捉专项单独复跑 12 passed。3 项 PostgreSQL 测试要求隔离的 `TRADING_TEST_POSTGRES_URL`，未对共享开发数据库运行破坏性测试。Ruff 和 `git diff --check` 通过。

## 代码验收基线

另一个隔离 Ubuntu Compose project `mw-dynamic-capture-20261212` 仍保留，地址 `http://localhost:19645`，用于之前的 PG14.24 seed smoke；不作为用户主开发入口。

## 边界和控制

此次只部署后端 API/MCP/worker；没有新增手机 UI 表单。动态捕捉真实 H4/D1 ATR 输出、追入越限、暂停撤单、MT4 EA 回执及模拟订单联验仍待完成。部署通过不代表已具备实盘交付结论。

持久开发实例按[当前状态](../../current-status.md)的 `mw-dev` launcher 使用：

```bash
mw-dev status
mw-dev up
mw-dev stop
```

此次恢复命令仅需针对 API 与交易 worker；停止或回退不删数据、volume，也不恢复其他服务的旧配置。
