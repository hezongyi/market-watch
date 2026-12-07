# v2.1.1 四项质量改进：单 PR 整合验收

原需求基线 `v2.0.20/586d8110`，本次整合基线 `v2.1.1/bb0d9bd37daa915dbd2081abf04da86c9f2836eb`。用户要求将 #156–#159 收敛为一个 PR，保留全部最新 MT4/MCP 和日历提醒成果，不合并 main、不打正式 tag、不发布生产、不提交真实订单。

F1：安装产物身份、additive runtime JSON 和有限时段配置摘要；无新 schema/依赖变更。A 的 CI/test tooling 单独为 P0。所有构建/测试在 Ubuntu Docker；破坏性 PG 检查使用隔离测试库。原始实现、官方证据和历史结果见[12 月 6 日记录](../v2020-quality-20261206/README.md)。

## 整合内容

四项功能及已有回归保留：Android assemble/lint/unit tests 和 required summary；四手机主流程及失败证据；安装 API、每个后台角色和当前执行 Web bundle 独立 build；只读有限时段配置面板与24小时临期提示。将 #159 的 compose metadata 合同及两份实际网页产物切换脚本一并迁入。

以最新 main 新建分支后 squash 原累积候选 c83062af；解决生成器和 MorePage 两处冲突，同时保留九品种/NZD UTC closures/实际七天约束与 TradingPage 全高/脏表单/忙状态/深链接。保留 main 的独立交易 PG、交易格式及浏览器 CI；补齐 API trading_runtime 输出和角色独立构建回归。MCP Demo 客户端与其测试未改。

## 当前配置及部署边界

只读实际 mw-dev API env：EUR_USD、USD_CAD、XAU_USD 均为 `oanda-sg-reviewed-20261207-through-20261214`，窗 `[2026-12-07T00:00Z,2026-12-14T00:00Z)`。不使用昨日旧配置覆盖续期。后台到期通知仍只覆盖 main 已有的三个 MVP 品种；新面板按真实目标显示状态，九品种生成器支持不等于自动配置/通知九品种。保留 Notification/Outbox 的持久去重、旧提醒失效与投递前复核。

实例 Ubuntu Docker mw-dev，入口 https://quant.kookvv.com:8443/m/，实际持久 launcher 为私有 `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。操作入口 `mw-dev status/up/stop`；任何切换前重新核对镜像/挂载/并发，只定向修改必要服务。本次已定向部署 API/Web 288e59cb；所有实际环境值和挂载相同，trading/data/market/notification/TLS/ntfy 容器 ID 均未变化，见 deployment.json。既有后台无 build metadata 的记录保持未知，API 不将自己的身份填入后台。

## 本次验证

代码候选 `288e59cb9e202acba550a2e807f8df4336eaee18`，后续提交整理证据并修复下述测试时钟竞态，不改运行代码。

| 检查 | 结果 |
| --- | --- |
| Ubuntu Docker 后端合同 | 81 passed / 1 skipped；该 skipped 为需隔离 PG 的 reminder 用例，随后真实 PG 组已执行通过；Ruff 通过 |
| CI 分类/required 合同 | 15 tests passed |
| 构建生命周期 | 61 tests passed，含每个 compose 服务独立 context 的标签/包内 metadata 一致性 |
| 隔离 PostgreSQL 14.24 | 49 passed，含 runtime JSON、交易并发/前驱迁移、MCP、动态条件及 reminder 投递前续期复核；已有 Alembic 弃用提示 3 条 |
| 已安装 API 候选 | 不挂应用源码、不设 PYTHONPATH，python -I 读回正确 metadata；挂载测试和脚本后 33 passed，含真实 PG、旧 unknown 与 trading 独立 build、时段与既有 reminder |
| Web | build:ui 以及常规 web/Dockerfile 的完整许可构建均成功；logs、trading-format、transport、resume 检查通过 |
| 手机主流程 | login/data-workflow/symbol-search/more 全部通过，[机器结果](mobile-smoke.json)；[More](mobile-more.json)含会话临期跨界、旧状态、恢复和取消 |
| 手机交易 | 原 main 最新交易页 fixture 通过，[结果](mobile-trading.json)，未修改交易功能实现 |
| 两个实际网页产物 | [结果](web-build-swap.json)：旧版本为20ad7202，新版本288e59cb；候选可见，打开文档保留旧身份，重新导航后采用新身份。同 SHA 重建的原合同证据保留在历史目录 |
| 持久 mw-dev R1 | [HTTPS/实际接口](runtime-readonly.json)、[部署网页](deployed-browser.json)：CA验证HTTPS、ready、认证health/session-config/accounts、下载清单可读；新源码身份一致；More/交易抽屉只读通过 |

以上组之间存在重叠，不将数量相加为独立测试数。安装测试第一次挂载层级过浅导致 generator fixture 的 parents[2] 越界，改为 /verify/backend/tests 后33项通过；这不涉及产品修复。浏览器测试采用容器显式 Chromium 路径及NSS依赖。部署截图浏览器忽略证书只用于视觉采样，真实HTTPS请求另用配置CA完整验证。

实际摘要有9个目标：3 valid（EUR_USD、USD_CAD、XAU_USD），6 missing。缺配置明确展示，本次只整合并交付代码、保留今日三个有效profile，不以昨日9目标预演覆盖现有配置。缺失六项的后续有限配置应用是独立运维事项，不能称九品种配置已生效；不会自动扩大后台通知三品种范围。没有新增demand、写历史、修改规则或执行交易。

候选镜像明细见[images.json](images.json)：task `mw-quality-v211-20261207`、project `mw-dev`、purpose `acceptance`、builder `market-watch-ubuntu`。API使用[专用Dockerfile](acceptance-api.Dockerfile)，复用现有MT4锁定依赖层，requirements.lock在基础镜像和源码hash均为 `1cffdb4a766641f42136bf7b0f997bc2a03569baac59a1b4033e686b1bd210b3`，完整删除旧应用并重新安装新应用；不声称从空缓存重新下载依赖。Web使用正常根context与web/Dockerfile完整构建，许可库不入Git。

构建调用任务工作树deploy/ubuntu/mw_docker.py build，显式repo/task/project/purpose/component/tag；API额外传file指向本目录Dockerfile。宿主已安装mw-docker未覆盖。新标签为market-watch-api:quality-v211-288e59cb和market-watch-web:quality-v211-288e59cb，实际launcher保存固定image ID。

私有回退文件 `~/.local/share/market-watch-quality-v211-20261207/run.before.json`；只提取本次 API/Web 旧 image 字段恢复到当前 launcher，再用同一文件 `docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps api web`。不整份覆盖后续配置。普通状态/启动/停止入口 mw-dev status/up/stop；本次定向启动未执行迁移或重建后台。APK下载只读挂载保留。测试PG mw-v2020-quality-pg复用原隔离volume，结束后停止、不删volume；候选和工作树保留。

## 独立 review

固定对比 bb0d9bd3...288e59cb，两名独立agent各自复核。

### Standards

无硬性违规或阻塞。MT4/CI防护、独立trading身份、context来源核验及UTC时长修复均保留。一个非阻塞判断：构建脚本和浏览器解析器有重复metadata规范化；当前职责隔离且项目要求简单维护，本次不为它增加跨环境共享模块。

### Spec

无新增代码findings。MT4/MCP、交易面板保护、独立trading记录、NZD支持和三品种reminder均保留，旧NZD拒绝断言改EUR_CHF符合白名单变化。该review时列为待验的CI/安装/PG/手机/R1已分别执行或由下列CI链接给出最终状态，不拿历史证据替代。

Standards：0阻塞、1可选维护建议；Spec：0代码findings。

## PR 与 CI

替代单PR [#161](https://github.com/hezongyi/market-watch/pull/161)，base main/v2.1.1。初始实现CI 47787780269被证据提交取消；47789678400中Web/Android/Compose通过，后端4704通过后在交易生命周期fixture遇到SNAPSHOT_STALE（1失败、3跳过）。原测试先冻结时钟再读取真实时间快照，跨越毫秒边界会使快照处于未来；Docker内注入1毫秒偏差精确复现同一失败。将模拟时钟起点设为初始快照captured_at后，同一注入下四个币种/票据组合全部通过，产品新鲜度检查不变。随后完整trading测试组101通过、3个未配置PG前置跳过，Ruff通过；原真实PG验收结果仍适用于未改运行代码。以 #161 当前 checks 的最终运行结论为准。只有本次新CI完成后才关闭被取代的 #156–#159，保留其分支、讨论和历史原结果。Issue #155继续记录分支保护与独立运维余项；不自动关闭未落地事项。

分支保护仍 strict backend/web/compose、GitHub Actions App15368；android summary 代码已包含，保护追加须在获准合并、main 真实产生 context 后落实。原四个 PR 待替代 PR 通过后标记 superseded 并关闭，原分支保留。
