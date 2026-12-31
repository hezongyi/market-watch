# Market Watch v2.14.0 · OMS 个人盯盘助手交互稿

**MW-v2.14.0-OMS-WATCH · R2**　[实施方案](../../plans/oms-watch-v2.14.0.md) · [正式验收](../../acceptance/oms-watch-v2.14.0.md)

[打开新版](https://pages.kookvv.com:8443/p/0d68fb090c465d455ba203f253409fba/) · [内网](http://192.168.7.33:18090/p/0d68fb090c465d455ba203f253409fba/) · [固定 R2](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T140610-16052e8142/)

独立条目 `mw-oms-watch-v2-14-0`，网页库版本 `20261231T140610-16052e8142`。原型源提交 `cbd6451a`，单文件 SHA-256 为 `f12b532002ce6a3f6d66eeb84dee5cbd3361af9a75433f9f348d34d343da978b`。[R1 固定稿](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T133917-96f9bb2817/)和旧五计划原型保持独立。分享页免登录，只用示例数据。

## 评审路径

手机点击左上角版本切换场景，桌面点击左栏。点右上「＋」进入新建，调整趋势线、手数、份数、止损、保本与可选止盈。审阅后选择“模拟批准并启动”，先确认仍在等待券商回执，点“演示挂单确认”，再演示成交、可选保本、平仓，返回列表看分组。右上旋转箭头重置。同一计划操作连续追加记录，详情返回总览保留结果。场景选择器用于载入另一组独立样例，切换或刷新可能重置演示。

建议再走三条路径。

1. “挂单改价中”对照目标与原价，模拟确认后检查执行记录。进入“调整计划”重新审阅，核对生效版。点“更多操作”查看撤销范围。
2. “部分成交”先演示保本，再演示余单异价成交，逐票检查保护。另一次先演示止损，确认余单仍在并手动撤余单。
3. “账户断线”返回总览，检查全部卡片的时效。模拟重连后回看中断和恢复。再看“穿线未成交”和“通知异常”。

生产目标为 `/m/trading` 的计划页。以下 ID 可用 `?scene=edit&light&big` 形式直达，图表和逐票从对应父页进入。常规图为 `<ID>.png`，浅色样例为 `<ID>-light.png`。截图位于工作树忽略目录 `artifacts/oms-watch-v2.14.0/r2/out/`，可重新生成。

| ID | 入口与关键断言 | 对应正式组件或数据 |
|---|---|---|
| list | 5 个计划，展开桥接、进程、行情和核对状态。方向、实际手数、保护、下一步。异常样例返回列表核对其分组 | TradingPage、TradingPlanList，服务端 workflow 和摘要 |
| edit | ＋，示例 EURUSD 空，0.06 手分三份，保本与 TP 默认关。切换品种、周期、方向并即时试算，错误 SL 禁止审阅 | PlanEntryPage、lotAllocation、PositionRules，合约与报价 |
| chart | 调整锚点，选择周期与 A/B 后返回保留输入 | TrendLineEditor、EntryChart，批准的行情源、收盘柱和投影 |
| review | 审阅，示例止损价差 15 USD，费用 0.48 USD，回退再审 | PlanEntryPage，真实服务端试算和审批摘要 |
| checking | 行情缺口，明确未挂与自动复核 | EntryWatch，行情准备进度、最后有效时间 |
| sending | 审阅 → 模拟批准，仍为待确认，不能算已挂 | Workflow 回执、券商指令及快照 |
| rolling | 原挂价 1.06270，目标 1.06250，确认前保留原价 | EntryWatch、touch_update、改价回执 |
| missed | 图表穿线，无连续 Bid 证据，未发现成交且不追单 | PlanWatchTimeline、订单历史和信号依据 |
| notice | 总览与审阅显示通知不可用 | 通知通道及投递状态 |
| refused | 一票成交、一票拒绝、一票未发，逐票核实 | PlanHoldings、touch_progress |
| waiting | 3 票已确认，换柱复核 | EntryWatch、PlanOverview，订单回执和快照 |
| partial | 成交 0.02 手，仍挂 0.04 手 | PlanHoldings，按票汇总余量与余单 |
| held | 初始 SL 已核实，等待 Ask 条件 | PlanOverview、当前管理版及止损事实 |
| safe | 逐票已保本，仍有仓位 | 保护执行记录、实际入场价和 SL |
| offline | 上次有效数据，当前未知，恢复后继续 | accountConnection、监督及新快照 |
| unknown | 需人工核对，禁止重发 | TradingPlanSheet、原命令与核对入口 |
| tickets | unknown → 核对原指令，或详情 → 逐票核对 | PlanHoldings、订单详情、PlanWatchTimeline |
| closed | 全平且无余单和未决 | CompletedPlan、历史成交和 workflow |

## 限制与复现

沿用 v2.3 视觉，界面待用户评审。虚构报价、K 线、方向预设、锚点间距、时间、风险与费用仅供演示。拆分调用仓库 `lotAllocation.ts`，其余试算均为简化示意。演示按钮按预设结果追加事件，未对接真实时钟、行情、券商和消息服务。仅演示 EURUSD 与 USDCAD，示例调整仅覆盖部分可选操作，异价组通过逐票核对。正式页不得接入演示导航、模拟动作或任何样例下单值。真实品种选择、权限、审阅变化、原生返回、离开草稿确认、存量操作和异常边界按实施方案验收。

在仓库现有 Ubuntu Docker Node 22 环境中挂载仓库和已安装的 web/node_modules，提供中文字体、匹配的 Chromium 及可写的 /out，禁用网络。容器内从本目录执行以下命令。CHROME 可指定浏览器路径。

```bash
export NODE_PATH="$(cd ../../../web/node_modules && pwd)"
node build.cjs
node verify.cjs
sha256sum /out/index.html
```

`verify.cjs` 检查 320、375、390、412 像素宽的深浅主题与普通/大字号，断言核心文案与横向溢出，共 15 个主场景 × 16 组视口配置。另测图表、票据、大小手数、交易方向、禁用条件、返回、调整确认、余单、异价逐票保本、平仓后各票终态、通知失败与异常恢复。未连接交易账户，未验证正式页面、真实终端或 Android 真机。
