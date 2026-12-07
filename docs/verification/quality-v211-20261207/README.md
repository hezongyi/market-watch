# v2.1.1 四项质量改进：单 PR 整合验收

原需求基线 `v2.0.20/586d8110`，本次整合基线 `v2.1.1/bb0d9bd37daa915dbd2081abf04da86c9f2836eb`。用户要求将 #156–#159 收敛为一个 PR，保留全部最新 MT4/MCP 和日历提醒成果，不合并 main、不打正式 tag、不发布生产、不提交真实订单。

F1：安装产物身份、additive runtime JSON 和有限时段配置摘要；无新 schema/依赖变更。A 的 CI/test tooling 单独为 P0。所有构建/测试在 Ubuntu Docker；破坏性 PG 检查使用隔离测试库。原始实现、官方证据和历史结果见[12 月 6 日记录](../v2020-quality-20261206/README.md)。

## 整合内容

四项功能及已有回归保留：Android assemble/lint/unit tests 和 required summary；四手机主流程及失败证据；安装 API、每个后台角色和当前执行 Web bundle 独立 build；只读有限时段配置面板与24小时临期提示。将 #159 的 compose metadata 合同及两份实际网页产物切换脚本一并迁入。

以最新 main 新建分支后 squash 原累积候选 c83062af；解决生成器和 MorePage 两处冲突，同时保留九品种/NZD UTC closures/实际七天约束与 TradingPage 全高/脏表单/忙状态/深链接。保留 main 的独立交易 PG、交易格式及浏览器 CI；补齐 API trading_runtime 输出和角色独立构建回归。MCP Demo 客户端与其测试未改。

## 当前配置及部署边界

只读实际 mw-dev API env：EUR_USD、USD_CAD、XAU_USD 均为 `oanda-sg-reviewed-20261207-through-20261214`，窗 `[2026-12-07T00:00Z,2026-12-14T00:00Z)`。不使用昨日旧配置覆盖续期。后台到期通知仍只覆盖 main 已有的三个 MVP 品种；新面板按真实目标显示状态，九品种生成器支持不等于自动配置/通知九品种。保留 Notification/Outbox 的持久去重、旧提醒失效与投递前复核。

实例 Ubuntu Docker mw-dev，入口 https://quant.kookvv.com:8443/m/，实际持久 launcher 为私有 `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。操作入口 `mw-dev status/up/stop`；任何切换前重新核对镜像/挂载/并发，只定向修改必要服务。当前尚未部署本次整合镜像，不把旧验收冒充新 R1。

## 本次验证

执行后填写准确结果；新整合 CI、安装包读回、MT4/MCP/提醒兼容及手机 More/交易回归均需记录。两轴独立 review 分别报告。历史证据保留而不计入本次新通过项。

分支保护仍 strict backend/web/compose、GitHub Actions App15368；android summary 代码已包含，保护追加须在获准合并、main 真实产生 context 后落实。原四个 PR 待替代 PR 通过后标记 superseded 并关闭，原分支保留。
