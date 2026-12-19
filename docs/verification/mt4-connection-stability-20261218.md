# MT4 桥接与手机连接稳定性验收

本记录于 2026-12-18 UTC 验收，目标为开发实例 `mw-dev`，不包含生产。

## 修复

- API 数据库池调整为 `pool_size=4`、`max_overflow=2`。当前容器运行配置与目标值一致。
- Windows 实盘和模拟桥接均经局域网地址访问 `wss://192.168.7.232:18443`，使用同一开发实例 CA 校验证书。没有关闭 TLS 校验。模拟安装此前仍走外部域名，已补上 CA 校验并切换到局域网端点。
- 手机交易页短暂读取失败时保留最后一次账户快照。只有认证失败才清除会话数据。快照超过时效后价格和连接状态变灰，收到新快照后恢复。
- Web 单独构建并部署为 `market-watch-web:mt4-connection-stability-20261218-r1`。API、交易/行情/通知工作器、TLS、数据库和下载挂载未替换。

## 运行态证据

- 开发入口 `/readyz` 返回 `ready`。开发实例 API 当前健康。
- Windows Live Bridge 与 Demo Bridge 任务均为 `Running`，各自只有一个执行器，MT4 身份与本机绑定一致。两个局域网 WSS TCP 会话均建立。
- API 数据库中实盘和模拟账户快照均持续更新，EA、券商及快照完整状态为在线，4 个报价在采样时处于 15 秒新鲜窗。
- API 池连接超时及 HTTP 500 在本次观察窗口均为 0。
- Web 更新及模拟桥接切换时，相关 WSS 会话短暂重连。重试到旧会话保护窗口结束后均重新接受。
- 连接握手的 403 来自桥接单执行器保护。服务端以最近快照时间拒绝 20 秒内的并行执行器，客户端每 5 秒重试。该保护避免两个终端同时处理命令，不代表 TLS 或凭证失败。当前窗口未观察到它持续发生。
- 实盘 OMS 账户 `enabled=false`，本轮未创建命令、未提交真实订单。MT4 快照中的 `trading_allowed=true` 是终端自动交易许可状态，不代表 OMS 实盘执行已启用。
- 22:21 UTC 的 3 次采样中，两边任务均运行且单执行器，快照年龄约 0.2–0.9 秒，EA、券商及快照完整状态在线。
- 周五外汇收市后，EURUSD、XAUUSD、USDCAD 报价已超过 8 分钟未更新，而 BTCUSD 仍在约 2 秒内更新。这是品种报价时效与桥接快照时效的区别，不是账户桥接断开。
- 模拟账户有 1 个 EURUSD 活动计划，但外汇已收市，且没有未决或未知命令。模拟桥接切换只重启了 Demo Bridge，没有修改计划或订单。

## 自动化检查

- `PYTHONPATH=.:backend pytest -q backend/tests/test_trading_agent_recovery.py`：3 passed。
- `MOBILE_CONNECTION_ONLY=1 node tests/mobile-trading.browser.cjs`：通过。覆盖暂时 503 保留旧状态、过期灰显、恢复、连接状态和交易许可隔离。
- `ruff check adapters/mt4/agent/agent.py backend/tests/test_trading_agent_recovery.py`：通过。
- `npm run build:ui` 与 `npm run build`：通过。构建保留仓库已有的移动端 bundle 体积提示。
- `git diff --check`：通过。
- Web 实际提供的手机 JS 与 CSS 的 SHA-256 分别为 `2c1152df9365d7e1d0369ff14457c26691260eda9f39a3043a58de373aeb394a` 和 `6060b7b5b88617cc7f7bb1363b4c5552164a7dd81b0dc13821eb1452dd082d28`，与提交源码使用 Docker 的 `MW_BUILD_INFO={}` 构建参数生成的资源逐字节一致。镜像标签保留构建时基线 `a5c8cc4` 与 dirty 标记，制品内容已由散列核对。

## 运维边界

账户快照在线表示 MT4 桥接与采集链路持续工作，不表示每个品种始终有新 tick。单品种报价可以变旧，而账户快照仍新鲜。手机现在会保留页面并将过期数据灰显。

WSS 入口经过开发实例 TLS 和 Web Nginx 到 API。仅部署 Web 或重启桥接任务也会短暂断开对应会话，客户端在服务端的单执行器保护窗口结束后自动重连。若后续再次观察到 403 重试，应同时记录任务启动时间、API WebSocket 日志和账户快照年龄，以区分部署重启、旧会话保护与网络断流。
