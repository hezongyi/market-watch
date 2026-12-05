# 2026-12-05 CI 与观测排查

## CI：下载限流，原提交重跑通过

v2.0.19 的 main SHA `fea467444e4a3408451c452080a6fd28bfb1befa`，
[run 47265746187](https://github.com/hezongyi/market-watch/actions/runs/47265746187)。
attempt 1 的 Android `Build and lint debug shell` 失败于解析 Gradle 插件依赖，
多项 Maven Central POM 请求返回 `429 Too Many Requests`；尚未进入应用编译或 lint。
不是从最终 exit code 推测限流，已取得 job 144816278431 的完整下载错误。

使用 REST `POST /repos/hezongyi/market-watch/actions/runs/47265746187/rerun-failed-jobs`
只重跑失败任务。attempt 2 同 SHA Android 成功，最终八项检查全部 success；
其余成功检查来自原 attempt，不声称重新执行了完整后端。

补丁只给已有 `actions/setup-java@v4` 增加官方支持的 `cache: gradle` 和
`mobile/client` 的 Gradle 脚本、properties、wrapper 文件分键。
参考 [setup-java v4 缓存说明](https://github.com/actions/setup-java/blob/v4/README.md#caching-packages-dependencies)。
不改变 JDK、SDK、依赖仓库、APK 版本或检查命令。缓存降低重复下载需求，不能保证首次下载不再被限流。
本补丁的 PR CI 与上述旧提交重跑分别核实。

## 观测：按时段和实际恢复解释

实际应用主机 Ubuntu Docker `mw-dev`，入口 <https://quant.kookvv.com:8443/m/>，
业务库沿用既有远端开发库。此轮只读 API、限定 SELECT 和限量 Docker 日志，
没有服务重启、代理变更、业务写入、规则修改或生产操作。

2026-12-05 15:32 UTC 快照：累计 2254 次行情、376 次 health 采样，
没有采样请求错误。该时点黄金确认错误占 387 次采样，pricing unavailable 占 65 次 health 采样；
这是持久状态的重复采样数，不能称为 387/65 个独立事故。

随后按 15:38 UTC 前样本拆分黄金确认错误：

| 区间（UTC） | 分钟采样 | 证据及边界 |
| --- | ---: | --- |
| 12-04 11:33 | 1 | 11:34 已无错误且 candle_ready；当时日志有读取/TLS 超时，连接世代改变 |
| 12-04 12:26 | 1 | 12:27 错误消失，但 candle_ready 仍 false；随后确认前沿继续推进，不能只凭错误清除宣布恢复 |
| 12-05 03:01–07:03 | 243 | 确认前沿保持 12-04 22:00 UTC；07:04 换世代后错误消失，candle_ready 仍 false |
| 12-05 13:11 起 | 至快照 148 | 错误仍在；运行偏好显示 candles HTTP 504，确认前沿仍停在相同位置 |

周五 13:00–20:59 UTC 的黄金采样中，报价、确认和恢复均就绪，每小时确认前沿推进 60 次。
21 点一小时内出现一次源错误采样及少量恢复态；22:00 后没有新的已确认分钟。
这排除了“黄金从前一日一直未恢复”的解释，也不排除已记录的真实短时传输故障。

保留日志自 12-04 01:55 UTC 起至读取时：97 条 `oanda_rest_failed`、16 条
`pricing_transport_failed`、15 条 `pricing_stream_ended`、1 条 ownership lost、1 条 EOF。
这些是日志条目数，采样与重试次数均不是独立事故数。只证明观察到 TLS/读取超时、504 和断流，
不能据 `route=upstream` 或一次新连接成功进一步认定是哪一网络节点故障。

## 会话 unknown 的已证原因

运行 `ALERTS_OANDA_LIVE_SESSION_PROFILES` 为空。黄金和欧元所持 Instrument profile 的有限审核窗口
为 2026-10-11 至 **2026-10-18 UTC**，当前 `profile_reason=outside_reviewed_window`；
其余受观测品种为 `missing_profile`。因此 unknown 有明确配置依据，不是采样器漏读 closed。

本次重新 GET [OANDA SG 官方时段](https://www.oanda.com/sg-en/trading/hours-of-operation/)，HTTP 200：

- 普通 FX（不含 TRY）：纽约周日 17:05 至周五 16:59；每日 16:59–17:05 暂停。
- 黄金 XAU/USD：纽约周日/工作日 18:05 至 16:59。
- NZD 另有 Auckland 06:59 起六分钟暂停。

纽约 12-04 17:00 对应 UTC 22:00，与实际最后确认前沿相邻，支持周末停盘解释。
但网页规则不等于这次账户已经安装、审核了有效日历，也不能替代边界分钟、假日和价格口径核对。
旧有限期生成器只支持 EUR_USD、GBP_USD、XAU_USD，不覆盖全部九个观测品种。
本次不直接延长旧窗口、不套用通用日历，不把空成功响应认定为完整闭市证据。

当前九个活动 LiveState 未发现 expected=true 且仍未确认的 LiveMinute；
周末游标可推进而最新确认前沿静止，符合当前空响应保守处理。
这只是当前 SQL 快照，不能证明历史上从无缺口，也不能把周末 ready=false 自动算故障。

下一项宜独立刷新账户适用的有限运行会话配置，先核对全部目标品种与官方特例；
使用现有 live-session override，不改已发布历史身份，不从本轮诊断扩展成永久自动日历更新。

## 本轮检查与保留事项

- main 原 SHA CI 重跑 8/8 success；缓存补丁另走 PR CI。
- 本人自审、`git diff --check` 通过。Ubuntu Docker 运维检查 90 passed、9 skipped、
  12 deselected、33 subtests passed。首次尝试完整本地 ops suite 时，这 12 项因 API 依赖镜像
  缺 Git/Docker CLI 而失败；明确排除后只报告环境支持的子集，不修改测试或将完整套件写成通过。
  Git/Compose 用例及 workflow 实际执行由 PR CI 覆盖。
- 私有证据：`~/.local/share/market-watch-dev/updates/runtime-observation-20261205/`；
  包含限量服务日志、官方 action 说明、本次时间线及下载错误，不提交原始配置/账户/凭据。
- 长期采样仍运行，截止 **2026-12-07 00:00 UTC / 北京 08:00**；未删除辅助容器或输出。
  状态、停止命令见[原观察记录](../runtime-status-20261204/README.md)。
- Android 真机清单按用户要求暂缓，未记通过；备份/恢复核查、ATR 优化及生产部署均不在本轮。
