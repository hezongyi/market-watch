# R4 开发模拟证据 · B1

## 离线复现

在安装项目测试依赖、Linux Landlock 和 libseccomp 的仓库环境运行 `python scripts/oms_validate.py --suite r6 --format json`。只运行 EURUSD H1 合成双向样例，退出码 0 仅表示这两条路径满足断言。断网 Docker 首次完整运行耗时 5771 ms，峰值 157976 KiB，JSON 5217 字节。进程墙钟 60 秒、CPU 55 秒、地址空间 1 GiB、临时文件单个 64 MiB、报告 2 MiB。关闭命令即停止使用，不注册真实账户或常驻服务。回退时移除模拟模块、脚本和镜像内合成适配器，恢复时钟及两处行情入口。无业务数据迁移。

- 真实调用顺序为 service.save_plan、workflow_actions.preview/start、management.tick、bridge.dispatch、MockTerminal.execute、bridge.receipt/sync、positions.settle_broker_exits、finish_flat。虚拟端提供合成行情、时间、账户心跳和券商。订单先参与下一笔行情撮合，后续快照由 OMS 自行核对。
- 2026-10-06 09:00 UTC 起两条路径各三票 0.01 手。多头 1.10200 → 1.10210，空头 1.09800 → 1.09790。换柱三次修改，触价三票成交，再各修改三票保本。止盈后各三次券商平仓核对和一次计划结束。假定固定点差 0.00010、零费、零延迟。结果不证明 MT4、真实授权及通知投递可用。
- `backend/tests/test_oms_lab.py` 覆盖快照不刷新报价、周末、时间倒退、重启幂等、双向挂单与止损、拒绝缺失隔离条件、重复执行和删除保护等反例。连同 test_trading_watch_r6.py 首轮 44 项通过，后补的两个重启用例单独通过。尚需完整重启、故障恢复、时间跳跃对照与容量测试。

## 开发实例只读抽查

2027-01-01 在 mw-dev 使用只读事务查询最新已发布历史版本。EURUSD、USDCAD 均为 ny17，版本声明范围 2020-12-31 22:00 至 2027-01-01 00:14 UTC。仅核验 2026-12-29 UTC 当日 M1 数据块，分别有 1438 和 1432 条，相对 1440 个自然分钟少 2 和 8 条，未把缺口视为休市。字段为 timestamp、OHLC、volume、complete。quotes 表按品种只留单点，未查到连续双边逐笔历史、历史点差及两个品种的账户最低收费配置。不能据此断言实际零费用。没有逐笔证据时同柱先后无法判定。

## 前端核查

离线预览提交 811b4bbf，按 web/tests/oms-preview/README.md 构建。开发模拟及历史复盘分别进入，使用固定样例，无真实写入。TradingPage 的账户和计划读取、TradingSession 与本地快照需按环境隔离。trading.ts、TradingPlanList、CompletedPlan、PlanHistoryPanel、LinkedOrderSheet、OrderChart、TrendLineEditor 等直接请求需改由会话注入。planBars 的 Date.now、定时拉取和翻页上界需使用虚拟游标。页面连接状态的现实计时须与业务时间分开。已验证 CandleSurface 合成供数，正式画线、指标与跨周期验收仍待完成。
