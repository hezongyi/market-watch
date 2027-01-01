# MW-v2.15.0-OMS-VALIDATION R4 · 交互预览 P1

这是隔离的界面样例，未注册到正式 Vite 构建路由。使用已有 CandleSurface、WatchReview、TradingPlanList、WatchCard、TradingOrderList 和 TradingOrderFacts。固定报价、示例锚点、审阅和保护动作只演示手势与导航，四区编辑、实际调价、撮合、恢复和盈亏由正式实现另验。预览的继续按钮只读取本机样例进度。

在 web 目录的 Node 22 测试容器内运行 `node tests/oms-preview/build.mjs`，随后用 `CHROME=/path/to/chromium node tests/oms-preview/test.cjs`。独立文件位于 `artifacts/v215/OMS-R4.html`，截图在同级 out 目录。禁止接入交易凭据。

新建复盘 → 绘制示例趋势线 → 创建计划 → 模拟启动 → 下一事件 → 点击持仓卡片 → 调整保护 → 模拟确认 → 订单详情 → 返回首页 → 继续复盘 → 下一事件 → 结果。320/390/412 三种宽度分别用本地 HTTP 或离线文件运行，检查网络调用、异常和横向溢出。P1 已跑通，首轮检查后统一图表明暗配色并补齐示例余量。真实图表菜单入口和实际 OMS 操作留待 D03、D04、R03 验收。
