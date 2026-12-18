# MT4 桥接与手机连接稳定性验收

本记录于 2026-12-18 UTC 验收，目标为开发实例 `mw-dev`，不包含生产。

## 修复

- API 数据库池调整为 `pool_size=4`、`max_overflow=2`。当前容器运行配置与目标值一致。
- Windows 实盘桥接改为经局域网地址访问 `wss://192.168.7.232:18443`，使用私有 CA 校验证书。没有关闭 TLS 校验。Windows 的 Live Bridge 任务运行且只检测到一个执行器。
- 手机交易页短暂读取失败时保留最后一次账户快照。只有认证失败才清除会话数据。快照超过时效后价格和连接状态变灰，收到新快照后恢复。
- Web 单独构建并部署为 `market-watch-web:mt4-connection-stability-20261218-r1`。API、交易/行情/通知工作器、TLS、数据库和下载挂载未替换。

## 运行态证据

- 开发入口 `/readyz` 返回 `ready`。开发实例 API 当前健康。
- Windows Live Bridge 任务为 `Running`，执行器数量为 1，MT4 身份与本机绑定一致，快照文件年龄低于 1 秒。
- API 数据库中实盘和模拟账户快照均持续更新，EA、券商及快照完整状态为在线，4 个报价在采样时处于 15 秒新鲜窗。
- API 池连接超时及 HTTP 500 在本次观察窗口均为 0。
- Web 更新时两条桥接连接短暂重连。它们在约 15 秒内重新接受，随后实盘快照年龄低于 1 秒。此前一组相同类型拒绝发生在桥接任务启动后，重试到旧会话保护窗口结束即恢复。
- 连接握手的 403 来自桥接单执行器保护。服务端以最近快照时间拒绝 20 秒内的并行执行器，客户端每 5 秒重试。该保护避免两个终端同时处理命令，不代表 TLS 或凭证失败。当前窗口未观察到它持续发生。
- 实盘 OMS 账户 `enabled=false`，本轮未创建命令、未提交真实订单。MT4 快照中的 `trading_allowed=true` 是终端自动交易许可状态，不代表 OMS 实盘执行已启用。

## 自动化检查

- `PYTHONPATH=.:backend pytest -q backend/tests/test_trading_agent_recovery.py`：3 passed。
- `MOBILE_CONNECTION_ONLY=1 node tests/mobile-trading.browser.cjs`：通过。覆盖暂时 503 保留旧状态、过期灰显、恢复、连接状态和交易许可隔离。
- `ruff check adapters/mt4/agent/agent.py backend/tests/test_trading_agent_recovery.py`：通过。
- `npm run build:ui` 与 `npm run build`：通过。构建保留仓库已有的移动端 bundle 体积提示。
- `git diff --check`：通过。

## 运维边界

账户快照在线表示 MT4 桥接与采集链路持续工作，不表示每个品种始终有新 tick。单品种报价可以变旧，而账户快照仍新鲜。手机现在会保留页面并将过期数据灰显。

WSS 入口经过开发实例 TLS 和 Web Nginx 到 API。仅部署 Web 也会短暂断开桥接会话，客户端在服务端的单执行器保护窗口结束后自动重连。若后续再次观察到 403 重试，应同时记录任务启动时间、API WebSocket 日志和账户快照年龄，以区分部署重启、旧会话保护与网络断流。
