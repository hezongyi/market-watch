# 移动端交易 UI 一致性验收记录

对应[六批实施方案](2026-12-22-mobile-trading-ui-consistency.md)。源码起点为 1dd00154，浏览器完整回归使用 0fa5c665 的 Web 镜像，后续 40e3d71f 只修订测试步骤，326ccbbb 修正从加仓详情进入转交时的定位。参考 [V2.3 视觉基准](../verification/2026-12-15-v23-trading-preview/README.md)。页面保留整页方案、三组展开、计划空态无新建按钮、订单页加号和持仓净盈亏卡入口。

## 场景、实现和回归入口

表内标识对应实施清单。通过 Web 目录的 tests/mobile-trading.browser.cjs 运行交易场景，入场专项使用 tests/mobile-entry-modes.browser.cjs。专项环境变量设为 1，每次独立启动。完整回归清除专项变量。MOBILE_PARITY=1 开启交易场景截图，MOBILE_TRADING_OUTPUT 指定脱敏输出目录，MOBILE_TRADING_DIST 可指定镜像静态产物。

| 清单 | 核对内容 | 夹具与截图索引 |
| --- | --- | --- |
| U01–03 | 账户、菜单、分组和安全区。以 EntryRows、PlanModule、TradingCard 和固定底栏复用为主，表单保留原生校验 | MOBILE_PLAN_UI_ONLY 的 new、new-holdings、plan-composer；入场全量的账户、模板、规则图标和 16px 圆角断言 |
| E01、E06 | 不再重复调整标题。原入场锁定，修改版本、立即影响、返回保留草稿和取消审批分别验证 | MOBILE_AMENDMENT_ONLY 的 editRules、reviewRules |
| E02–04 | 入场、止损、保本、加仓和退出沿用原参数，规则编辑分区和勾选热区统一。未新增策略 | 入场全量、MOBILE_PROTECTION_ONLY、MOBILE_MANAGED_EXIT_ONLY；MOBILE_SCALE_ONLY 的 scale-editor、scale-review |
| E05 | 共用模板列表行和规则摘要。保留专项保存与目标绑定，不能以无来源的模板替换已批准版本 | 入场 MOBILE_LIBRARY_ONLY；交易 MOBILE_HANDOFF_ONLY 分别组合 MOBILE_TEMPLATE_ONLY、MOBILE_ADD_TEMPLATE_ONLY、MOBILE_CROSS_TEMPLATE_ONLY |
| O01–03 | 目标单、当前价位、部分平仓余量、撤单影响和历史交易金额分区。历史只读，缺失不补零 | 交易全量的 partial、pending、order-modify、order-cancel、closed-detail、archive-order-detail-375 和图表返回；计划联动 replay |
| M01 | 转交、加入、解除、批量核对，规则变动和余量单独分区 | MOBILE_HANDOFF_ONLY、MOBILE_TRANSFER_ONLY、MOBILE_RELEASE_ONLY 的 join、transfer、transfer-existing、reviewTransfer、release |
| M02–03 | 批准、未知回执、归档、下一步、时间线、持仓、版本和四类规则 | MOBILE_PLAN_UI_ONLY；MOBILE_TRANSFER_ONLY 与 MOBILE_OVERVIEW_ONLY 组合的 main、offline、stale、timeline、proof、positions、versions；再附加 MOBILE_RULE_DETAILS 核验四种规则 |
| T01–02 | 概览标题、年份和月度下钻，归档只读默认已实现，计划分组、空态和长标题 | MOBILE_MONTHLY_ONLY、交易全量和计划专项的 list、empty、paused、finished、stopped、draft |
| T03–05 | 保留白底盈亏卡，对齐两个分布的标题。订单筛选、历史日期、月份、品种、筛选后净额 | MOBILE_PNL_ONLY、MOBILE_ARCHIVE_PNL_ONLY、入场全量和交易全量；history、historyFilter、plans |
| T06 | 计划历史触底继续，刷新从第一页重新读取。当前订单复用盈亏分布已核对的完整快照，省去额外分页请求和暂停刷新；冲突或重复票号拒绝合并 | 计划专项断言刷新游标依次为 0、20；盈亏专项在 201 笔夹具下检查版本冲突仅显示首批 200 笔、重试后 201 笔、按品种筛到最后一笔 |
| V01–02 | 构建、金额与状态单测、浏览器回归、界面比较和开发实例只读核对 | 下文区分正式 Web、夹具和真机范围 |

## 验收范围

- Ubuntu Docker 构建包含 TypeScript、Vite 和移动壳构建。mobile-plan-presentation.cjs、mobile-trading-format.cjs、两个完整浏览器入口均通过。入场夹具的报价时效为 15 秒，并行截图会使该报价过期。未放宽应用时效，完整入场用例另行独立运行。
- 交易截图使用 320、375、412 宽度，浅色与深色，14、21 字号。输出文件按 宽度-主题-字号-场景.png 命名。模板和保护专项按各自脚本命名。抽看重点入口并检查布局断言；不同数据、时间、整页与抽屉的图像不主张全屏像素相同。专项截图保存在工作区外，不随代码提交。
- 实际账户检查只在开发实例选择 MT4 模拟账户，浏览器拦截交易写请求。模拟下单、批准、转交、平仓仅使用隔离夹具。未执行真实券商交易，未更换后端或数据库，未发布生产。Android 真机由用户另验。
- 回退时仅恢复 Web 上一镜像及对应启动配置。此次上线前为 market-watch-web:plan-management-1dd00154，首次验收镜像为 market-watch-web:plan-management-0fa5c665。回退后复核 build-info、readyz 和移动壳清单，保留数据库及其他服务。

## 开发实例结论

- `mw-dev` 的 Web 运行 `market-watch-web:plan-management-326ccbbb`。核实 build-info 中 source_sha、dirty=false、移动壳 54a1ae0e3965d1a6、readyz 就绪。容器 ID 对比仅 Web 变更。
- 本轮各批次累计 52 个命名场景，各有 12 组截图，共 624 张。已校验文件可解码、视口宽度和组合完整性。逐场景重点抽查与自动布局断言不能等同于 624 张逐像素一致。
- 最终镜像专项通过四类规则、持仓及挂单详情、普通转交、调整、跨目标绑定。加仓详情专用入口展开并定位设置，未自动启用任何交易规则。
- 最新部署只读复验覆盖概览、计划、订单、单笔订单详情及历史，四个标签均有内容且无整页横向溢出。22 次交易读取，0 次拦截交易写入，0 个页面脚本错误。未以真实账户执行任何交易命令。

## 2026-12-23 补充复验

- 在 48cf3e91 的验收基础上，b864719b 统一规则勾选、时段选择、加仓试算、模板管理、影响确认与盈亏分布。6c85d776 修正大字号持仓数量单位换行。原有验收结论按此次复验补充。
- 旧版 52 个场景 × 3 宽度 × 2 主题 × 2 字号均有同名截图。另增手动操作影响确认、模板绑定、交接冲突三个场景。逐张计算前后版 RGB 差分和包围框，任一通道差值大于 12 计入差异率。另含专项在内共比对 838 对。抽看原型对应画面和差异较大的页面，图表随时间变化，原型抽屉与已确定的整页布局保留区别。无原型状态按交互与布局检查。
- 320 宽大字下发现报价尾数、数量单位换行，调整报价布局后再次从最终镜像提取静态产物运行持仓转交并复拍确认。交易及入场完整浏览器回归、四类规则详情、保护、加仓风险、平仓、模板、跨目标绑定、冲突恢复、两类盈亏分布专项均通过。各批累计覆盖，最终镜像单独验证持仓转交。
- 开发实例仅将 Web 从 plan-management-326ccbbb 更新至 plan-management-6c85d776，移动壳 bf8d427f738a2d38。重建时 readyz 短暂返回 502，重试恢复，随后连续三次就绪。模拟账户四个标签和订单详情只读复验通过，22 次交易读取、0 次交易写入、0 个页面错误。未运行 Android 真机验收。

## 2026-12-23 · v2.4.0 基线补充修复

在 9dbac9fc 上提交 401febd5。针对移动端入口执行以下复验。未改变后端模板协议、交易执行、行情、统计或风险参数。

| 项目 | 场景与检查 | 结果 |
| --- | --- | --- |
| E05 版本来源 | 交易脚本同时设置 MOBILE_TRANSFER_ONLY、MOBILE_OVERVIEW_ONLY、MOBILE_VERSIONS_ONLY、MOBILE_TEMPLATE_SOURCE。V3 待批且只剩入场，仍从已批准 V2 选择保护，断言提交来源为 2 | 通过 |
| E05 版本冲突 | 入场脚本 MOBILE_LIBRARY_ONLY。模拟另一页面先保存、冲突后禁止提交、加载最新版本并保留输入、主动确认再保存、归档 | 通过 |
| E06 关键变化 | MOBILE_AMENDMENT_ONLY。审阅显示新增的原仓比例、触发和止损，另列执行影响。无稳定匹配的规则按移除或新增列出，完整规则仍可展开 | 通过 |
| T04、T06 | MOBILE_ARCHIVE_PNL_ONLY 加 MOBILE_HISTORY_LAYOUT。离线切换按计划和按订单、空态、恢复后加载、切换日期。MOBILE_PLAN_UI_ONLY 的第二页包含同 ID 的更新记录，检查新状态、去重、刷新和返回 | 通过 |
| E03、E04、T05 | 入场脚本 MOBILE_PROTECTION_ONLY、MOBILE_SCALE_REVIEW。交易脚本 MOBILE_PNL_ONLY、MOBILE_ARCHIVE_PNL_ONLY。三宽度、两主题、两字号。订单与历史各两种布局 | 84 张，长总额和历史分布标题单行断言通过 |
| 开发实例 | Web 6c85d776 → 401febd5，移动壳 ae15f338f4778d49。核对 build-info、readyz、模拟账户四个标签及订单详情 | 只重建 Web。22 次读取，0 次交易写请求，0 个页面错误 |

截图期间测试报价过期时改用明确指定回落买入的夹具。切账户后等抽屉退出再进入分布，避免重复点击已卸载的关闭按钮。均未放宽应用校验。另计调整审阅、历史按订单、按计划和筛选各 12 张，合计 132 张。工作区离线报告 trading-ui-acceptance-9.html 基于本轮各阶段测试产物汇总。最终镜像单独复验两类盈亏分布。

边界：移动端保存规则限定批准版本，未改变其他客户端调用后端的权限。历史缓存为当前页面已有记录，未新增离线数据库。Android 真机键盘、安全区、返回手势由用户另验。无直接原型的场景参考同类组件，未做全部页面与 V2.3 同数据逐像素签收。

最终镜像 401febd5 的 TypeScript、Vite、移动壳构建通过。静态产物在 Ubuntu Docker 内运行 mobile-plan-presentation、mobile-trading-format 和未限定场景的 mobile-entry-modes.browser、mobile-trading.browser，全部通过。
