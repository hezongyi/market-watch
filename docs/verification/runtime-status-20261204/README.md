# 当前状态整理、稳定性与性能观察

## 范围与风险

基线为 `v2.0.18 / 47967ff7`，工作树 `market-watch-runtime-status-20261204`。本 PR 为 P0 文档整理，不含业务源码、依赖、schema 或运行配置修改。
测量发现的问题在独立 PR #151 修复并更新开发 API，下文分别记录。用户明确排除备份与恢复能力核查；未执行该类检查。

当前状态入口为 [`docs/current-status.md`](../../current-status.md)，任务范围见[Issue 草案](../../issues/runtime-status-20261204.md)。只读运行证据与性能原始记录私存于 `~/.local/share/market-watch-dev/updates/runtime-status-20261204/`，不提交凭据、用户截图、私有配置或完整 API 响应。

## 运行身份只读核对

2026-12-04 01:58 UTC 初检、后续完整文件复查：API、market-runtime、data-worker 各 248 个 Python 文件与基线一致；Web 构建输入与 `7e4b17bf` 相同。notification-worker 的 11 个行情／历史模块不同，关键通知模块匹配，按实际差异记录。没有重建上述服务。

数据库只执行 `SELECT version_num FROM alembic_version` 和 `SHOW server_version`；结果为 `bf59_history_block_sharing`、PostgreSQL 14.24，revision 与源码唯一迁移 head 一致。没有执行迁移、备份检查或数据库恢复。

## 有截止时间的观察

- 主机：Ubuntu 本机 Docker，复用现有 API 镜像与 `mw-dev_default` 网络；辅助容器 `mw-status-observe-20261204`，不发布端口。
- 限额：0.1 CPU、128 MiB、32 pids、只读根文件系统、移除 capabilities；私有输出目录可写，凭据与公共 CA 文件只读挂载。
- 行情每 60 秒读取 `/api/market-data/live/status`；后台每 300 秒读取 `/api/health`。只有认证使用 POST；不新增采集需求，不读取备份健康字段，不发送通知、不自动修复。
- 记录品种、真实源时间年龄、报价序号、确认前沿、恢复、会话证据及角色进度；不保存账户、token、价格明细或通知操作链接。
- 计划截止 **2026-12-07 00:00 UTC / 北京时间 08:00**，届时自动退出。覆盖周末维护窗口和周一开市是观察目标，不是已通过结论。
- 7 秒 Docker smoke 已结束：4 次行情读取、2 次后台读取，无请求错误。短 smoke 只验证采样器入口，不作为长期稳定性证明。

状态与停止命令：

```bash
docker inspect mw-status-observe-20261204 --format '{{json .State}}'
cat ~/.local/share/market-watch-dev/updates/runtime-status-20261204/observation/summary.json
docker stop -t 20 mw-status-observe-20261204
```

原始采样保存在同目录 `samples.jsonl`。中断后保持 `interrupted`，不能把观察时长补写为完成；容器和私有记录保留，不自动删除。

最终判断需要关联业务进度。闭市或未知日历不直接归为断流；一次报价过期不认定整条链路失败；轮换角色有进度也不证明已激活候选。固定价格保护导致暂缓时不绕过规则。

## 手机与性能

用户选择自行按[真机清单](../../acceptance/mobile-current-20261204.md)操作并反馈。ADB 无设备；APK 清单与下载 hash 已验证，锁屏、点击、确认及覆盖安装未标记通过。

当前性能测量先复用实际部署页面，限定为 Ubuntu Docker Chromium 的手机视口。记录 CPU throttle、操作顺序、JS 长任务、IndexedDB 写入、请求时长和错误。业务写入拦截；派生准备被拦截的影响单列，不冒充完整曲线准备验收。

本轮先形成当前基线；不同实盘输入的样本不能用于承诺提升百分比。没有确定性复现和可比数据时，不修改生产逻辑。ATR 旧延迟偏差按[原独立事项](../runtime-market-20261026/performance-followup-20261028.md)保留。

### 2026-12-04 当前测量结果

实际页面、412×915 手机视口、4 倍 CPU throttle；每轮使用新浏览器 context、禁用 Service Worker，首屏稳定 10 秒后测量。顺序为数据／告警／更多／自选各停留 4 秒，再观察自选 10 秒。

| 轮次 | 稳态长任务数 | 长任务总计／最大 | IDB put | SSE 消息 | JS 错误 | 测量阶段订阅 500 |
|---|---:|---|---:|---:|---:|---:|
| 1 | 4 | 340 / 144 ms | 36 | 118 | 0 | 7 |
| 2 | 4 | 356 / 116 ms | 33 | 161 | 0 | 9 |
| 3 | 6 | 583 / 139 ms | 39 | 164 | 0 | 8 |

三轮均装载 12 行自选；每轮拦截 3 次 sparkline prepare，没有拦截其他业务写入。以上不能冒充完整派生曲线准备或真机触感验收，也不与不同实盘输入的历史结果计算改善百分比。

三轮均出现 `/api/charts/stream/subscribe` 约 8 秒后 500。实际 API traceback 指向 `market_stream_api.resolve → provider_chart.metadata → yahoo_catalog.chart_metadata → provider_yahoo.metadata` 的 TimeoutError。该事实进入独立分支 `fix/yahoo-stream-metadata-20261204` 处理；不把页面没有 JS 异常当作行情订阅正常。本轮文档 PR 不包含该修复。

### 独立修复复测

[Draft PR #151](https://github.com/hezongyi/market-watch/pull/151)（`1465ff4a`）复用完整本地 Yahoo 元信息，保留首次加载的供源验证、正常后台刷新和价格读取。
Ubuntu Docker 针对性回归 124 passed / 80 PostgreSQL-dependent skipped，Ruff 通过。
2026-12-04 02:21 UTC 只替换持久 `mw-dev` 的 API；其余四个应用容器未重启，
规则生命周期和不可变版本摘要保持一致。候选镜像见[当前状态](../../current-status.md)。

同一脚本和页面三轮复测：注册 21/19/23 次全部 HTTP 200、0 JS 错误；
中位耗时 1412/1042/2580 ms，最大 3133/2492/5520 ms。
每轮仍拦截曲线 prepare，部分轮次还阻止通知观察写入；不将此结果等同完整曲线预热或真机通过。
长任务总时长 395/500/699 ms，输入与基线不同，不宣称 CPU 性能提高。
运行 API 的只读 resolve 探针覆盖四个已过期完整目录，禁止元信息供源调用仍通过（2.7–28.4 ms）。
注册成功不证明 Yahoo 新鲜价格已恢复。

此次 API 切换是长期观察背景之一，不把整个观察期表述为固定 API 镜像。
私有配置留档、浏览器明细及注册延迟见 `~/.local/share/market-watch-dev/updates/yahoo-stream-metadata-20261204/`。

## 验证进度

- 文档本人自审、`git diff --check` 通过；Ubuntu Docker 检查 13 份文档、101 个相对链接，无缺失。
- PR #150 首次 head `71ca18ef` CI 8/8 成功；本文后续状态更新另按最终 head 核实。
- 长期观察：进行中。
- 当前性能测量：基线三轮及修复后三轮完成；订阅修复 R1 通过，PR #151 CI 进行中。
- Android 真机：待用户反馈。
- 生产：未操作；本轮没有创建 tag 或合并 main。
