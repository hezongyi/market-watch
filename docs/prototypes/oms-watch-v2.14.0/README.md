# Market Watch v2.14.0 · OMS 个人盯盘助手交互稿

**MW-v2.14.0-OMS-WATCH · R1**　[实施方案](../../plans/oms-watch-v2.14.0.md) · [正式验收](../../acceptance/oms-watch-v2.14.0.md)

[打开新版](https://pages.kookvv.com:8443/p/0d68fb090c465d455ba203f253409fba/) · [内网](http://192.168.7.33:18090/p/0d68fb090c465d455ba203f253409fba/) · [固定 R1](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T133917-96f9bb2817/)

独立条目 `mw-oms-watch-v2-14-0`，网页库版本 `20261231T133917-96f9bb2817`。原型源提交 `d80e3a9b`，单文件 SHA-256 为 `afa09b8e3bc295e3a28dea621a281c7dbb29626ec77d2d4069c2d39b11fcab97`。旧五计划原型保持独立。分享页免登录，只用示例数据。

## 评审路径

手机点击左上角版本切换场景，桌面点击左栏。点右上「＋」进入新建，调整趋势线、手数、份数、止损、保本与可选止盈。审阅后选择“模拟批准并启动”，依次演示成交、保本、平仓，返回列表看分组。右上旋转箭头重置。演示只保留一组新增样本，切换场景可能替换该组，刷新即清空。

生产目标为 `/m/trading` 的计划页。以下 ID 可用 `?scene=edit&light&big` 形式直达，图表和逐票从对应父页进入。常规图为 `<ID>.png`，浅色样例为 `<ID>-light.png`。截图位于工作树忽略目录 `artifacts/oms-watch-v2.14.0/out/`，可重新生成。

| ID | 入口与关键断言 | 对应正式组件或数据 |
|---|---|---|
| list | 5 个计划，方向、实际手数、保护、下一步。异常样例返回列表核对其分组 | TradingPage、TradingPlanList，服务端 workflow 和摘要 |
| edit | ＋，示例 EURUSD 空，0.06 手分三份，错误 SL 禁止审阅 | PlanEntryPage、lotAllocation、PositionRules，合约与报价 |
| chart | 调整锚点，选择周期与 A/B 后返回保留输入 | TrendLineEditor、EntryChart，批准的行情源、收盘柱和投影 |
| review | 审阅，示例止损价差 15 USD，费用 0.48 USD，回退再审 | PlanEntryPage，真实服务端试算和审批摘要 |
| checking | 行情缺口，明确未挂与自动复核 | EntryWatch，行情准备进度、最后有效时间 |
| waiting | 3 票已确认，换柱复核 | EntryWatch、PlanOverview，订单回执和快照 |
| partial | 成交 0.02 手，仍挂 0.04 手 | PlanHoldings，按票汇总余量与余单 |
| held | 初始 SL 已核实，等待 Ask 条件 | PlanOverview、当前管理版及止损事实 |
| safe | 逐票已保本，仍有仓位 | 保护执行记录、实际入场价和 SL |
| offline | 上次有效数据，当前未知，恢复后继续 | accountConnection、监督及新快照 |
| unknown | 需人工核对，禁止重发 | TradingPlanSheet、原命令与核对入口 |
| tickets | unknown → 核对原指令，或详情 → 逐票核对 | PlanHoldings、订单详情、PlanWatchTimeline |
| closed | 全平且无余单和未决 | CompletedPlan、历史成交和 workflow |

## 限制与复现

沿用 v2.3 视觉，界面待用户评审。虚构报价、K 线、方向预设、锚点间距、时间、风险与费用仅供演示。拆分调用仓库 `lotAllocation.ts`，其余试算均为简化示意。演示按钮直接切换固定快照，不回放真实时间序列。正式页不得接入演示导航、模拟动作或任何样例下单值。真实品种选择、权限、审阅变化、原生返回、离开草稿确认、存量操作和异常边界按实施方案验收。

在仓库现有 Ubuntu Docker Node 22 环境中挂载仓库和已安装的 web/node_modules，提供中文字体、匹配的 Chromium 及可写的 /out，禁用网络。容器内从本目录执行以下命令。CHROME 可指定浏览器路径。

```bash
export NODE_PATH="$(cd ../../../web/node_modules && pwd)"
node build.cjs
node verify.cjs
sha256sum /out/index.html
```

`verify.cjs` 检查 320、375、390、412 像素宽的深浅主题与普通/大字号，断言核心文案与横向溢出，另测图表、票据、大小手数、交易方向、禁用条件、返回和演示流程。未连接交易账户，未验证正式页面、真实终端或 Android 真机。
