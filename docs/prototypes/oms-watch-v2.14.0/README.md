# Market Watch v2.14.0 · OMS 个人盯盘助手交互稿

**MW-v2.14.0-OMS-WATCH · R6**　[实施方案](../../plans/oms-watch-v2.14.0.md) · [正式验收](../../acceptance/oms-watch-v2.14.0.md)

[打开新版](https://pages.kookvv.com:8443/p/0d68fb090c465d455ba203f253409fba/) · [内网](http://192.168.7.33:18090/p/0d68fb090c465d455ba203f253409fba/) · [固定 R6](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/) · [固定 R5](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T223415-d5c1136313/) · [固定 R4](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T145245-24cae2e016/) · [固定 R3](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T143416-ac22adb725/) · [固定 R2](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T140610-16052e8142/)

独立条目 `mw-oms-watch-v2-14-0`，网页库版本 `20261231T225054-0d5f019db8`。原型源提交 `bef1378c`，单文件 SHA-256 为 `3d2e67cd0955250c88cb29df08b7e61aced79e63ae52e28e2dc763cb7c61350e`。[R1 固定稿](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T133917-96f9bb2817/)和[旧五计划原型](https://pages.kookvv.com:8443/p/5d695737b16ad9072a0d63100af65c31/)保持独立。分享页免登录，只用示例数据。

## R6 评审路径

先从[计划总览](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/)进入。账户栏和连接灯沿用正式组件。「概览」「订单」「历史」仅提示沿用范围。点右上角「＋」，先看「已有持仓」的无可接管示例，返回菜单后选「新建计划」。点铅笔打开名称抽屉。修改后点页头返回，可继续编辑或放弃修改。其他分栏、账户切换、真实接管与审批权限留在正式系统验证。

从[全部平仓](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=closed)查看复盘，点任一笔平仓核对后返回。固定样例为空单 3 票，每票 0.02 手，1.06250 入场、1.05950 平仓，每票毛利 6.00 USD，费用 0.16 USD，合计净额 +17.52 USD。交互演示产生的平仓没有完整费用回执，显示净额待核对。无成交撤销单独显示。

打开[多票均价](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=weighted)，核对三列后点「演示部分平仓」，查看余仓 0.08 手的新均价。点三列查看每票，返回列表复核同一组数据。另看[部分止盈](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=coverage)、[缺少止损](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=missing)与[挂单异价](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=staggered)。数值依据见验收表 A14。

试用[新建计划四区](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=edit)或[直接展开入场](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=edit&module=entry)。切换分区查看摘要。编辑计划名称、调整手数和止损，开启保本或止盈，再保存草稿。返回列表点「继续编辑草稿」可核对内容。预览只在内存中暂存一份草稿，再保存会替换，刷新或重置会清除。原型预填示例供试用。

再打开[持仓详情](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=held)与[挂单详情](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=waiting)，再试[部分成交](https://pages.kookvv.com:8443/versions/0d68fb090c465d455ba203f253409fba/20261231T225054-0d5f019db8/?scene=partial)。点击三列指标或核实条查看逐票，点「保护」展开依据。进入「过程记录」点事件，或在「交易思路与版本」核对当时批准的规则。顶部返回键逐级返回。

手机点击左上角版本切换场景，桌面点击左栏。原型底部带三角形的演示按钮用来推进示例，正式页不展示。点右上「＋」选择「新建计划」，调整趋势线、手数、份数、止损、保本与可选止盈。审阅后选择“模拟批准并启动”，先确认仍在等待券商回执，点“演示挂单确认”，再演示成交、可选保本、平仓，返回列表看分组。右上旋转箭头重置。同一计划操作连续追加记录，详情返回总览保留结果。场景选择器用于载入另一组独立样例，切换或刷新可能重置演示。

建议再走三条路径。

1. “挂单改价中”对照目标与原价，模拟确认后检查执行记录。从右上角「…」进入“调整计划”，更换周期后审阅前后差异。确认后核对生效版、旧审批记录。再次点「…」查看撤销范围。
2. “部分成交”先演示保本，再演示余单异价成交，逐票检查保护。另一次先演示止损，确认余单仍在并手动撤余单。
3. “账户断线”返回总览，检查全部卡片的时效。模拟重连后回看中断和恢复。再看“穿线未成交”和“通知异常”。

生产目标为 `/m/trading` 的计划页。19 个主场景可用 `?scene=edit&light&big` 形式直达，chart、sending、inspect、tickets、order、timeline、event 和 versions 从对应父页进入。常规图为 `<ID>.png`，浅色样例为 `<ID>-light.png`。截图位于工作树忽略目录 `artifacts/oms-watch-v2.14.0/r6/out/`，可重新生成。

| ID | 入口与关键断言 | 对应正式组件或数据 |
|---|---|---|
| list | 5 个计划，核对账户灯、计划菜单、接管空态和帮助。切换全部、持仓、挂单，展开桥接、进程、行情和核对状态。方向、实际手数、保护、下一步。异常样例返回列表核对其分组 | AccountIdentity、EntryRows、TradingPage、TradingPlanList，服务端 workflow 和摘要 |
| edit | ＋，四区折叠，加仓禁用。示例 EURUSD 空，0.06 手分三份，保本与 TP 默认关。切换品种、周期、方向并即时试算，错误 SL 禁止审阅 | PlanEntryPage、lotAllocation、PositionRules，合约与报价 |
| chart | 调整锚点，选择周期与 A/B 后返回保留输入 | TrendLineEditor、EntryChart，批准的行情源、收盘柱和投影 |
| review | 审阅，示例止损价差 15 USD，费用 0.48 USD，回退再审 | PlanEntryPage，真实服务端试算和审批摘要 |
| checking | 行情缺口，明确未挂与自动复核 | EntryWatch，行情准备进度、最后有效时间 |
| sending | 审阅 → 模拟批准，仍为待确认，不能算已挂 | Workflow 回执、券商指令及快照 |
| rolling | 原挂价 1.06270，目标 1.06250，确认前保留原价 | EntryWatch、touch_update、改价回执 |
| missed | 图表穿线，无连续 Bid 证据，未发现成交且不追单 | PlanWatchTimeline、订单历史和信号依据 |
| notice | 总览与审阅显示通知不可用 | 通知通道及投递状态 |
| refused | 一票成交、一票拒绝、一票未发，逐票核实 | PlanHoldings、touch_progress |
| waiting | 3 票已确认，换柱复核 | EntryWatch、PlanOverview，订单回执和快照 |
| weighted | 持仓三票，0.10 手减到 0.08 手，汇总随剩余手数变化 | 持仓、平仓历史与最新快照 |
| coverage | 第三票无 TP，止盈均价 1.05950、覆盖 0.06 / 0.10 手 | 已设止盈的余仓及全组余仓 |
| missing | 第二票无 SL，明确提示 1/3 票、0.03 手，进入逐票核对 | 券商止损事实与异常处理 |
| staggered | 分票改价时挂单均价 1.06256，查看趋势线逐票核对距离 | 当前实际挂价及回执 |
| partial | 成交 0.02 手，仍挂 0.04 手 | PlanHoldings，按票汇总余量与余单 |
| held | 初始 SL 已核实，等待 Ask 条件 | PlanOverview、当前管理版及止损事实 |
| safe | 逐票已保本，仍有仓位 | 保护执行记录、实际入场价和 SL |
| offline | 上次有效数据，当前未知，恢复后继续 | accountConnection、监督及新快照 |
| unknown | 需人工核对，禁止重发 | TradingPlanSheet、原命令与核对入口 |
| tickets | unknown → 核对原指令，或详情 → 逐票核对 | PlanHoldings、订单详情、PlanWatchTimeline |
| inspect | 点击图表或查看趋势线，比较已挂、目标、报价和复核时间 | EntryChart、EntryWatch |
| order | 持仓卡 → 查看订单，检查票号、适用版本、实际价格和保护 | PlanHoldings 和原订单详情 |
| timeline / event | 过程记录 → 事件详情 → 返回，查异常与恢复 | PlanWatchTimeline、PlanEventDetail |
| versions | 交易思路与版本 → 当前摘要或调整前的批准记录 | PlanVersions 与原审批事件 |
| closed | 全平且无余单和未决，复盘净额、平仓明细和返回 | CompletedPlan、PlanReplay、历史成交和 workflow |

## 限制与复现

R6 待用户评审。优先沿用当前正式交易页，实测范围分三类。

- 直接使用仓库中的 `AccountIdentity`、`EntryGroup`、`EntryRow`、`PlanReplay`、`PlanFullPage`、`PlanDetailLinks`、`PlanHoldings`、`PlanWatchTimeline`、`PlanEventDetail`、`PlanVersions`、`OrderParts`、`lotAllocation`、`orderPnl`、金额格式和交易组件样式。新建额外复用 `PlanModule`、`ToggleGroup`、`TradingDisclosure`、`trading.css` 的分区样式和 `plan-entry.css`。构建时在内存中仅取 `EntryChart` 的内置 SVG 绘图区。未打包许可图表库。
- `shared.jsx` 将虚构票据和事件转换为组件参数。列表、核心卡、规则摘要、表单内的输入与开关、挂单及异常票据、更多操作和确认页均为预览适配，使用内存导航。菜单、名称和管理抽屉使用本页原生对话框，正式沿用 MobileSheet。左侧或顶部场景切换及重置属于演示工具，不触发表单离开确认。旧版加仓和其他复杂规则保留在正式兼容验收中，新建只演示收紧后的模板。默认第三个计划使用存量异价夹具，分票的 SL 与 TP 用于查看均价和覆盖情况。
- 可评审计划区的信息顺序、点击路径与状态变化。未加载完整应用、账户切换、其他分栏内容和系统导航。无法据此判断真机效果、实际行情时效、成交和通知可靠性。

虚构报价、K 线、方向预设、锚点间距、时间、风险与费用仅供演示。均价用仓库 `decimalMath` 的定点工具计算，示例手数两位、报价五位。拆分调用仓库 `lotAllocation.ts`，其余试算均为简化示意。演示按钮按预设结果追加事件，未对接真实时钟、行情、券商和消息服务。仅演示 EURUSD 与 USDCAD，示例调整仅覆盖部分可选操作，异价组通过逐票核对。正式页不得接入演示导航、模拟动作或任何样例下单值。真实品种选择、权限、审阅变化、原生返回、离开草稿确认、存量操作和异常边界按实施方案验收。

在仓库现有 Ubuntu Docker Node 22 环境中挂载仓库和已安装的 web/node_modules，提供中文字体、匹配的 Chromium 及可写的 /out，禁用网络。容器内从本目录执行以下命令。CHROME 可指定浏览器路径。

```bash
export NODE_PATH="$(cd ../../../web/node_modules && pwd)"
node build.cjs
node verify.cjs
sha256sum /out/index.html
```

`verify.cjs` 检查 320、375、390、412 像素宽的深浅主题与普通/大字号，断言核心文案与横向溢出，共 19 个主场景 × 16 组视口配置。另测原账户标识、两项创建菜单、接管空态、名称和管理抽屉、放弃或继续编辑、历史复盘与订单返回、四区顺序与折叠、加仓禁用、保本和止盈开关、名称和草稿恢复、列表筛选和去重、图表、规则展开、独立过程和版本、旧审批内容、票据、大小手数、交易方向、禁用条件、返回、调整确认、余单、异价逐票保本、平仓后各票终态、通知失败与异常恢复。未连接交易账户，未验证正式页面、真实终端或 Android 真机。
