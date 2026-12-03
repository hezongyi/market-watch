# 开发实例成果收口验收

## 候选、范围与分类

基线 `origin/main@f6ce9d33`，工作分支 `feat/dev-closeout-20261203`，成果来源 `fix/managed-health-20261123@46d29433`。应用源码保持来源版本不变，本次补充 Issue 草案、脱敏代理事件、收口证据，并同步旧测试的通知预期与固定时钟隔离。

相对 main 的原始成果有 21 个提交：#147 的六个原始提交、十二个其他普通提交及三个集成合并提交。main 和 #147 head `45f2aee9` 都是收口候选的祖先，无需重放旧冲突。完整需求与范围见 [Issue 草案](../../issues/dev-closeout-20261203.md)。

分类 **F1**：告警结算、行情恢复和历史维护等重要后台链路；无新增 schema 迁移。前日模板的 `close_expiry_grace_ms` 为可选持久配置，创建模板后的旧版降级限制见[原验收](../previous-day-alert-20261120/README.md)，不能因“无 schema 迁移”认定可任意换旧镜像。

## 本轮本地验证

全部开发、构建与测试在 Ubuntu 本机 Docker。没有重建应用实例或在开发库注入测试行情、故障、告警及通知。

| 检查 | 结果 |
| --- | --- |
| 变更 Python 文件 Ruff、git diff --check | 通过 |
| 后台功能回归：模板/旧配置、结算、执行、恢复、流/账户报价、时区、晚发布与轮换 | 309 passed，5 skipped |
| 通知投递/噪声/运行组功能回归 | 33 passed |
| 独立 PG14.24：轮换/告警锁竞争、价格输入/结算、填充数据迁移与旧版 evaluator 围栏、历史模式及 mapping 迁移 | 合计 136 passed，分批完成（84 + 28 + 24） |
| 前端 TypeScript、Vite、原生图表资源和手机壳完整构建 | 通过，使用本机已有固定许可库，不提交许可资源 |
| Node 状态回归 | 桥接、价格控制器、时区/精度、新鲜度/乱序、事件定位、通知、缓存及前台恢复通过；chart-time 两个宿主时区均通过 |
| Chromium + 真实构建 UI、受控 API 夹具 | 手机报价性能、参考价格/时区及原生双边界几何通过 |
| Chromium + 固定许可 widget、受控 API 夹具 | 事件深链/跨周期/标记开关及前日模板桌面流程通过；写入仅发生在夹具内 |
| 独立 Standards / Spec review | 各 0 项已证实发现，无阻断 |
| 出站历史扫描 | 未发现实际运行凭据或私有许可/配置路径进入新增提交 |

本地 PG 测试使用任务独立 internal 网络、无对外端口、独立 tmpfs 数据目录。运行镜像默认不包含 git，且其中 app 用户不能读取宿主的私有 Git pack；兼容回归补充只读 Git 工具和对象挂载，并以宿主 UID 执行后通过。最先已完成的 84 项未因运行工具缺失被归为产品失败；价格兼容用例与历史/mapping 用例共 28 项另行完成。两批覆盖同一份未改变的候选代码。

继续运行剩余价格并发用例时，首个测试库的 512 MiB tmpfs 被 WAL 占满并退出，该轮不能计为通过。故障状态及日志已私存，未删除故障容器；其临时合成数据随 tmpfs 卸载丢失，无法事后补作 dump，不宣称完成该库归档。后续测试库显式使用 1 GiB tmpfs、128 MiB max_wal_size、30 秒 checkpoint，余下 24 项全部通过。以上均为任务合成测试库，不涉及开发或生产数据库。

其他测试入口限制也已区分：Vite 在只读 node_modules 下需要独立临时目录；许可图表流程需要完整 native 构建和明确的 probe 路径。本地 ops 全量尝试因应用镜像不含 Docker CLI 停止，不宣称其通过，交由 PR 的标准 CI runner 执行完整 ops/Compose 检查。PR CI 尚需以 GitHub 最终结果为准，不能引用 #147 的旧绿灯。

首轮完整 CI 发现 `test_composite_alerts.py` 的旧测试仍要求 15–30 秒已恢复报价缺口发送两条系统通知，与本次收口的短故障抑制规格冲突。独立执行同用例复现（1 failed / 1 passed）；同步系统通知/Outbox 数量为零、随后真实触发仅一条 Outbox。保留缺口审计、基准重建、无误触发及后续真实触发/去重断言；长缺口与真实投递后恢复通知仍由既有 execution 用例覆盖。随后 composite_alerts 与 price_alert_execution 两文件 **59 passed**，增量 Standards/Spec 均通过。不修改应用行为来迎合旧断言。

第二轮 CI 在通过 1011 项后发现 `test_confirmation_session.py` 的固定历史夹具只冻结 worker/adapter 时钟，遗漏 `live_window`；真实日期超过夹具 30 天后触发正确的保留窗口限制。仅补齐该测试的时钟冻结，保留全部探测次数、闭市跳过及错误状态断言；完整文件 **10 passed**，增量 Standards/Spec 各 0 项发现。应用的 30 天窗口策略不变。

本地额外全量探索运行在未提供 PostgreSQL 的应用镜像内，结果为 1938 passed、651 skipped、2 failed、3 errors 后按上限停止，不能认定全量通过。其中一项为上述时钟问题；FXCM 取消测试依赖的 `/usr/bin/python3` 不在精简应用镜像中，临时 runner 补齐解释器路径后完整 FXCM 文件 **29 passed**，不修改产品或测试。三项 provider fixture 错误为缺少 `TEST_POSTGRES_URL`；完整带 PostgreSQL 的 CI 仍是最终门槛。

## 实际运行版本对照

运行主机：Ubuntu 本机 Docker `mw-dev`。数据库仍为既有 Unraid 开发数据库。

| 服务 | 当前实际镜像 | 与候选的对应关系 |
| --- | --- | --- |
| api、market-runtime、data-worker | `sha256:f291065d5a9587d348d939322f68e817889447e8efb7c6b69a6814fe8afa9359` | 三服务各 248 个 Python 文件全部与候选一致；构建源码 bd1d1c9f |
| web | `sha256:e7ca008bd4a47a4cd7d1183f35ce4941b307d4dcf1b2d486a7d1ae77724e4eba` | 候选 Web/advanced-host 业务源码、依赖及构建脚本与镜像源码 7e4b17bf 一致 |
| notification-worker | `sha256:233bb3384e3196ac8a0add86e7500d8e4b424f4cd1dcf099ea4668b3a5a2a845` | 保留原 47efa86c 部署；notify、policy、显示时区、notification runtime、告警消息模块一致 |

notification-worker 整包有十一处市场/历史模块与候选不同，不能声称所有 worker 整包版本一致；本次新增市场/历史运行改动由前述三个服务承载。未改变通知工作组的现有行为或配置。所有应用、ntfy、TLS 容器的 ID、实际镜像、启动时间、环境及挂载指纹在本次前后保持一致。

## 真实行情与规则只读复核

2026-12-03 23:12:02–23:13:18 UTC，认证 HTTPS 四次采样：九个 OANDA 品种的报价序号和确认前沿均推进，每个品种至少一次 quote_ready，所有采样 candle_ready/recovery_ready，无报价或确认错误。23:12:28 UTC 样本 9/9 的三项 ready 同时为 true。

并非所有样本的所有报价都新鲜：全样本源报价年龄为 223–48193 ms；NZDUSD/GBPUSD 等在部分稀疏时段超过报价新鲜度阈值，API 如实返回 quote_ready=false。最初严格采样恰逢黄金日间休市尾部，记录了旧报价；开市后重新验证，没有通过修改游标、报价时间或 readiness 门槛制造通过。

十条真实规则的配置、版本和生命周期在采样前后保持。真实用户数据截图和原始状态私存，不作为公开夹具提交。不根据后台健康直接断言真实通知已送达手机。

可信 HTTPS 的真实手机自选页另有八次黄金采样：quote/candle/recovery ready 均为 true，价格和序号变化、行无 stale，报价年龄 264–6019 ms，JS 页面错误为 0。只读探针阻止了三次派生 sparkline prepare 请求，未发生告警、偏好或通知业务写入；这一限制未被描述为完整曲线准备验收。

## 访问、操作与回退边界

- 开发地址：<https://quant.kookvv.com:8443/m/>，Ubuntu HTTPS 18443。
- 持久操作入口：`mw-dev status`；需要启动时 `mw-dev up`，需要停止时 `mw-dev stop`。本次未执行启停。
- 实际展开配置沿用 `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`；不能输出或提交其中凭据。
- 无应用源码补丁或镜像切换，因此本次不需要应用回滚。既有镜像/配置与规则兼容边界仍保留；代理事件的配置回退独立记录，不能回退整个应用配置覆盖并行成果。
- 私有本轮证据：`~/.local/share/market-watch-dev/updates/dev-closeout-20261203/`，包含运行源码哈希、容器指纹、重复采样、规则快照及日志；浏览器原始证据在 `/tmp/mw-paio-browser/dev-closeout-20261203/`，交付时复制到同一持久私有目录。
- 只创建/更新 Draft PR，确认覆盖后关闭 #147，不删除原分支。合并 main 与生产发布分别需要用户明确授权。Android 真机触控和真实通知实收不在此次验收范围。
