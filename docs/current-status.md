# Market Watch 当前状态与后续事项

## 源码与运行核对

2026-12-12 核对的源码基线为 `v2.1.6`（`f93c992c`）。接手时重新核对分支、提交和标签，按[开发约定](../AGENTS.md)推进。每个服务的实际版本以运行镜像和构建信息为准。

- [MT4 接续验收](verification/mt4-continuation-20261212.md)记录了模拟与实盘隔离、周末验证结果和开市后待验项。模拟账户用于交易验收，实盘执行保持关闭。
- [待实现与验收清单](plans/pending/README.md)记录后续事项。[运行职责](../CONTEXT.md)和[交易接口约定](contracts/trading-mcp.md)说明各模块边界。
- [Ubuntu 操作手册](../deploy/ubuntu/README.md)说明如何核对持久开发实例与隔离项目。PostgreSQL 保持 14.24。旧镜像 ID、迁移版本和启动配置只代表当次采样。

2026-12-12 的 [v2.2 开发记录](verification/v22-20261212.md)区分本地候选和 mw-dev 运行基线，尚未正式发布。

更新：2026-12-07。此页是当前导航；专项验收保留原始日期、候选及边界，不批量改写历史文档。

## 2026-12-04 至 12-07 历史记录

以下结论、未验项和操作示例均限当次任务，不能据此推断当前配置或授权。

### v2.1.1 与质量改进整合

当前集成基线为 `v2.1.1` / `bb0d9bd37daa915dbd2081abf04da86c9f2836eb`，保留已合入的 MT4 Demo 桥接、MCP 客户端及三品种日历到期通知。四项质量改进从原 #156–#159 合并为单一候选，覆盖 Android 门禁、手机回归、实际构建身份和只读时段面板。单一 Draft PR [#161](https://github.com/hezongyi/market-watch/pull/161)；整合记录见[本轮验收](verification/quality-v211-20261207/README.md)。

12 月 7 日只读核验开发实例：EUR_USD、USD_CAD、XAU_USD 的实际审核窗已为 `[2026-12-07T00:00Z,2026-12-14T00:00Z)`。保留该续期及现有后台提醒；12 月 6 日的配置预演不作为当前应用方案。本次已定向部署288e59cb的API/Web并完成只读R1；其他后台容器及配置不变，实际时段摘要3有效/6缺少，未自动补配置。下面的旧源码及镜像描述保留为历史快照，不能代表本次实时状态。

### 源码与检查

- main 基线：`fea467444e4a3408451c452080a6fd28bfb1befa`，附注标签 `v2.0.19` 指向该提交。
- [PR #150](https://github.com/hezongyi/market-watch/pull/150) 文档和
  [PR #151](https://github.com/hezongyi/market-watch/pull/151) Yahoo 订阅修复均已合并；PR CI 各 8 项成功。
- [合并后 main CI](https://github.com/hezongyi/market-watch/actions/runs/47265746187)
  首次 Android 依赖下载遇 Maven 429；12 月 5 日只重跑失败任务，attempt 2 后最终 8/8 success。
- main tree 与 #150 同步主线后的受测 head `f2973351` 相同；包元数据仍为 `1.27.0`，
  APK 仍为 `0.1.6 / versionCode 7`。身份解释见[版本说明](versioning.md)。
- 目前源码包含前日高低模板、最终收盘确认、事件定位、显示时区、手机性能及行情／历史恢复成果，详见[收口范围](issues/dev-closeout-20261203.md)与[验收记录](verification/dev-closeout-20261203/README.md)。

### 实际运行与数据库

2026-12-04 01:58 UTC 初检、02:21 UTC API 更新：应用在 Ubuntu 本机 Docker `mw-dev`，入口 <https://quant.kookvv.com:8443/m/>，本机 HTTPS 18443。业务数据库沿用既有 Unraid 开发库；没有在 Unraid 创建验收实例。

| 服务 | 实际 image ID | 源码关系 |
|---|---|---|
| api | `sha256:3d46fd4e143522066e9fec9845547c0afbc1af9c20dc43704916809a934e3c68` | v2.0.18 加 PR #151 的 Yahoo 订阅修复，候选 commit `1465ff4a` |
| market-runtime、data-worker | `sha256:f291065d5a9587d348d939322f68e817889447e8efb7c6b69a6814fe8afa9359` | 已安装 Python 源码与 v2.0.18 一致 |
| web | `sha256:e7ca008bd4a47a4cd7d1183f35ce4941b307d4dcf1b2d486a7d1ae77724e4eba` | 构建输入与 `7e4b17bf` 相同；本轮未替换镜像 |
| notification-worker | `sha256:233bb3384e3196ac8a0add86e7500d8e4b424f4cd1dcf099ea4668b3a5a2a845` | 通知关键模块一致；11 个行情／历史模块保留较早版本 |

通知组差异已记录，不能描述为“所有服务整包都与 tag 相同”，也不能仅据镜像较早认定通知故障。`ntfy` 与 TLS 服务保持原实例。

数据库只读结果：PostgreSQL **14.24**，`alembic_version` 与当前源码唯一迁移 head 均为 **`bf59_history_block_sharing`**。
API 于 02:21 UTC 定向重建，其余四个应用容器 ID／启动时间保持原值。
13 条规则生命周期和 18 个不可变规则版本在切换前后 SELECT 摘要相同；持久配置仅更新 API image。

持久入口为 `mw-dev status`、`mw-dev up`、`mw-dev stop`。当前本机 launcher 读取私有 `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`，并使用既有远端开发库适配；不是直接按仓库默认 Compose 启动。需要定向操作时：

```bash
docker compose -p mw-dev \
  -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json \
  ps
# 确有该次任务授权时，使用相同参数定向 up -d --no-build --no-deps <服务> 或 stop <服务>。
```

生产为独立 Unraid 正式实例。本轮未重新核查其版本、传输镜像或部署应用；源码标签不代表生产已升级。

### 当时的运行职责

- `api.py`：认证、HTTP/MCP、查询与业务请求，不启动持续告警循环。
- `market_runtime.py`：报价与确认、组合聚合、告警指标、ChartAlert、激活及角色所有权。
- `data_runtime.py`：供应商浏览需求、连接维护、历史网络／计算、图表准备、shadow 与保留处理。
- `notification_runtime.py`：简报、通知投影、投递、保留及健康提醒。
- Web 与 Android 壳复用手机业务界面，ntfy 承担手机通知线路。

API 停机不暂停市场运行组判定。API ready、角色进度、报价、确认 K 线、规则执行与手机实收是六层不同证据。没有 active 规则时，角色心跳不能作为当前触发行为的证明。

### 当时的已知边界及后续事项

用户于 2026-12-04 认可整理、稳定性观察、真机验收及按测量优化，明确暂不考虑备份和恢复能力核查。本轮不重新纳入该项。

| 项目 | 当前状态 | 后续依据 |
|---|---|---|
| 版本、运行文档 | #150 已合并，v2.0.19 已推送；后续诊断更新另行 PR | [本轮范围](issues/runtime-status-20261204.md) |
| 行情长期稳定性 | 有截止时间的只读观察进行中 | [本轮观察与测量](verification/runtime-status-20261204/README.md)；结束前不声明通过 |
| Android 真机 | 12 月 5 日用户要求暂缓，保持未完成 | [当前版本手动清单](acceptance/mobile-current-20261204.md) |
| 当前手机性能 | PR #151 已合并，修复已部署开发实例，复测 63/63 注册成功，PR CI 全绿 | [历史手机性能证据](verification/mobile-performance-20261123/README.md)；当前结果见本轮记录 |
| 观测异常 | 盘中短时错误自行恢复；周末旧错误与未知会话分别记录。黄金/欧元有限会话 profile 已过期，其余多个品种缺失 | [12 月 5 日排查](verification/runtime-observation-20261205/README.md)；后续需重新核对有限运行会话配置 |
| ATR 判定时延 | 旧场景偏差保留，未被本次 CI 自动关闭 | [独立性能事项](verification/runtime-market-20261026/performance-followup-20261028.md) |
| 真实备用供源自动切换 | 已有能力／fixture 合同，尚无真实备用供应商交付结论 | [运行组验收索引](verification/runtime-market-20261026/acceptance-matrix-index.md) |

12 月 4 日 09:43–09:44（北京时间）三次采样中，9 个品种报价序号和确认前沿均推进，candle/recovery 均就绪；XAUUSD 报价年龄 279–1019 ms。NZDUSD 末次报价年龄 27742 ms，quote_ready=false。以上是短时结果；开闭市按会话证据分别解释，不插值、不伪造源时间。

01:59 UTC 起的观测中 active 规则为 0、`delivery_enabled=true`；本轮保留既有开关，未调整真实规则或通知配置。
当前手机测试和升级仍需实机结果。长期观察期间业务自然变化按采样时间记录，不把此处快照写成固定默认配置。

## 历史入口

- [交付历史](delivery-status.md)：早期阶段记录，顶部链接回本页。
- [手机批次实施记录](plans/pending/README.md)：目录名 pending 不表示所有项目仍未实现。
- [Android 当前工程](../mobile/client/README.md)：旧精确提醒工程仅存历史。
- [XAUUSD 专用代理事件](verification/oanda-egress-20261201/README.md)：健康检查误判已修复，本轮不调整私有代理。
