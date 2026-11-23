# EURUSD 自建实时恢复

## 问题与边界

2026-11-23 开发实例的 Dukascopy EURUSD 自建历史通过原有映射接续同账户 OANDA BID。实时开关开启，但确认分钟停在 10:44 UTC；流价格落后数十秒至数分钟，自选回退为旧确认价格。

本轮为 F1：修复重要后台行情恢复链路，增加同账户真实报价的自动读取路径；无 schema、规则配置或历史发布格式迁移。基于已部署手机性能候选 3d9364e8，保留该候选携带的图表、PAIO、时区、通知与手机性能实现。只部署 Ubuntu 持久 mw-dev 的 api、market-runtime，保留 Unraid 上已有开发数据库，未操作生产应用或改共享代理。

## 根因与实现

1. 失败确认事件的 window_start 在成功空响应后仍钉住同一历史窗口。恢复游标虽前进，下一次查询又被拉回原点。对已成功查询且无实际已观察未确认分钟的前缀推进查询边界；事件仍保持未恢复，未知分钟不会被判闭市或伪造为确认数据。真实当前分钟确认后才恢复。
2. 仅收到数据/新心跳不能证明价格及时。按品种检查持续到达的报价源时间；超过 15 秒门槛且连续延迟达到 15 秒时释放旧流。单次旧快照、稀疏旧价格不触发误切换，新的心跳也不会掩盖持续过期报价。
3. 实测新建流仍可能返回过期价格，而同配置账户 REST pricing 能及时返回报价。仅重连会重复暖机，故持续延迟后在同一采集世代改为每 2 秒一次的账户批量 pricing；保留真实 bid/ask、tradeable、源时间和递增序号，经过现有事务、序号/账户隔离、新鲜度、告警输入与展示接续链路。无伪造源时间或使用未确认 candle close 冒充实时买价。该连接持续使用批量报价，下一次正常连接重建重新尝试价格流。

REST pricing 是同源真实报价的离散采样，默认 2 秒，低于价格流的最高更新频率；两种原本都是采样，均不承诺捕获每个上游 tick。分钟线确认和缺口补拉仍使用原 candles 接口，收盘确认条件不变。手机仍由后端 SSE 推送。

## 回归

- 修复前两个原始回归均失败：成功空重试不推进、持续过期的流一直连接。
- 现场发现并补充“新心跳掩盖过期价格”的失败回归。
- 增加“同账户真实批量报价接续”的失败回归；修复前会抛超时，修复后保持 epoch 并递增序号。
- 初轮 SQLite + 隔离 PostgreSQL：129 passed，覆盖确认、所有权、并发写入、流恢复、维护循环。
- 完善自动报价接续后：流/恢复/worker/会话回归 85 passed；认证、账户报价及告警输入 62 passed。
- 最终安装镜像（不以 PYTHONPATH 覆盖运行包）关键回归：56 passed。
- Ruff 与 git diff --check 通过。

测试仅在 Ubuntu Docker，PostgreSQL 使用任务独立网络、无映射端口、独立 tmpfs 数据目录；未往持久开发库注入测试行情/故障或改真实告警。

## 部署与复查

候选源码：18d2279d。
候选镜像：sha256:3c3f3ce32ebb9a500bd11ee33690a687c206500f1eb5eede693d4ba245f266ad。
三份修改后运行模块的实际安装源码 SHA-256 与工作树一致。
实例：Ubuntu Docker mw-dev，https://quant.kookvv.com:8443/m/。

持久启动/停止入口（仅定向处理本次两个服务）：

```sh
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps api market-runtime
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop api market-runtime
```

配置及容器检查留在私有目录 ~/.local/share/market-watch-dev/updates/eurusd-live-20261123/，不提交凭据。原 api 镜像 sha256:7cd7a237332dbe2f90d97937142b577d77bbc3d4bd647aa1609268569d96bba1；原 market-runtime 镜像 sha256:233bb3384e3196ac8a0add86e7500d8e4b424f4cd1dcf099ea4668b3a5a2a845。回退时只替换当前 run.json 的这两项 image，再执行定向启动；不得整体恢复旧配置覆盖其他任务。

## 真实运行结果

- 14:47:20 UTC 开发实例自动检测持续过期价格并切到 rest_pricing，epoch 保持 1562，没有再次重启暖机。
- 14:48:30–14:50:30 UTC 连续七次采样：EURUSD 全部 healthy，quote_ready/candle_ready 均为 true，源报价年龄 1,216–5,451 ms，价格/序号持续变化，同一 epoch。确认前沿由 14:48 推进至 14:50 UTC。
- 修复前卡住的 10:44–14:48 UTC 区间：canonical M1 244 条/244 分钟，已观察但未确认 0，组合已确认前沿等于来源前沿；不仅是重新显示当前价格。
- 真实 HTTPS 认证页面 14:47:50–14:48:13 UTC 八次 API + DOM 对照：价格持续更新，无延迟标签、行不再 stale，零浏览器错误。截图见 watch-eurusd.png；精简证据见 browser-and-gap.json。
- 额外核对九个活跃 OANDA 品种：采样时均 quote_ready/candle_ready，EURUSD 的持续验证另见 stable-observation.json。该结果不是长期上游稳定性承诺。
- 12 个真实规则的 ID/状态/版本/次数、配置哈希、429 个历史版本数量与 149 个数据集数量前后完全一致；所有服务环境变量保留，web/data-worker/notification-worker/ntfy/tls 容器均未重建。无测试通知或真实规则写入。
- 既有 XAUUSD 自动基线激活任务仍有 OperationalError，修复前即存在，未在本次修改其任务或基线；不据此宣称所有历史维护任务均已修复。XAUUSD 当前报价与确认在本次样本中可用。
- 测试 PG 已做 dump 和实际恢复，非空探针值校验一致，再定向退役本任务临时容器及网络；候选/回退镜像与证据保留。
