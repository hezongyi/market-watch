# 开市后 CHF Demo 券商联验（2026-12-07 SG）

本阶段完成真实券商基础往返和后台连续分批、到期撤单；**不是 M1/M2/M3 全量最终验收**。
用户要求阶段完成后再集中提交和处理 PR/CI，本轮没有 commit/push、PR 更新或 CI 操作。
工作树 `market-watch-mt4-mobile-mvp-20261205`、分支 `docs/mt4-mobile-mvp-20261205`，
基础 HEAD `f734097c`；前阶段及本轮未提交成果均保留。

## 实际执行与结果

Windows `ssh win-think`，独立 portable 安装 `C:\App\MarketWatch-MT4-Demo`，
精确绑定 CHF Demo；原 `C:\App\Dukascopy MetaTrader 4` 未改。
应用运行于 Ubuntu 本机 Docker `mw-dev`，手机入口 `https://quant.kookvv.com:8443/m/`。
身份、登录和 token 只在私有配置中读取；仓库不保存完整账号、登录会话或原始终端日志。

| 真实券商步骤 | 结果 | 证据 |
| --- | --- | --- |
| EURUSD 0.01 手受保护市价买、卖及全平 | 均成交、SL/TP 符合批准、关闭并归档 | `broker-execution-matrix.json` |
| USDCAD、XAUUSD 各 0.01 手买入及全平 | 均完成，CHF 费用及盈亏保留原币 | 同上；其他两品种卖单未逐项做 |
| EURUSD 四类挂单 | 最终候选均创建→修改价格保留 SL/TP→取消→归档 | 四个 `*-confirmed` 场景 |
| 实际换 ticket 的部分平仓 | 0.02→平0.01＋余0.01；原 UUID unknown 后核对显式券商关联记录恢复，余仓全平 | `eurusd-partial-002`，保留 unknown 和纠正回报 |
| 后台连续分批 | 一次批准→后台0.02入场→半平→自动核对新 ticket→余半全平→归档 | `background-partial.log` 及事件；验收端0个 `/commands` POST、0个人工恢复调用 |
| 后台到期撤单 | 一次批准→后台挂单→修改保留保护→到期取消→归档 | `background-expiry.log`；验收端0个 `/commands` POST |
| agent 重启与 unknown 查询 | 在未知部分平仓时重启，未重发；查询后先持久保存纠正回报，再向后端报告 | 同 UUID 及显式 broker linkage |
| 原生取消历史核对 | 6项、0失败，交易禁用时读取真实历史，含错误身份/hash/数量等拒绝 | `cancellation-history-native.json` |

验收参数是明确的 Demo 工程夹具，不是用户策略定稿：市价/挂单手数0.01，部分平仓入场0.02；
首例单笔USD风险上限5，其余10、账户累计上限20；外汇点差上限0.001、偏离0.0005，
黄金分别2、1。SL/TP 随批准版本固定，初始保护直接随订单提交，未做无保护补单。
操作使用认证 HTTPS session/CSRF；没有宣称 Android 真机点击批准或键盘/通知交互已验。

## 真实联验暴露并修复的问题

1. 计划引用修改挂单被误判为必须持仓：按动作区分 pending/position，保留原数量、保护及 hash 检查。
2. MT4 `OrderDelete` 成功后会短暂返回旧 pending 缓存：EA 仅调用一次交易函数，随后最多刷新事实5秒；
   未确认进入 unknown。后端也拒绝将 pending 或错误 ticket 的回报当作取消成功。
   首个 BuyLimit 暴露此问题，其后明确 cancelled 历史已用于归档；四个最终候选场景均为明确 cancelled。
3. 迟到取消历史：精确身份、持久执行 hash、同 ticket、数量及价/SL/TP 全匹配才允许 EA 只读恢复同 UUID。
   本轮原生测试证明匹配器实际运行；没有故意注入超过5秒的券商历史延迟。
4. Dukascopy 部分平仓换 ticket：用**原生券商 journal 的显式 old→new 记录**，结合绑定账号、
   指令窗口、唯一关系、关闭历史、新鲜余仓快照、数量守恒及原始订单 hash 恢复。
   不从 comment 或相似 ticket 猜测。agent 查询 unknown 时自动核对；无证明仍冻结。
5. 恢复写入支持“备份完成、替换前崩溃”的重试：只复用完全相同的旧 unknown 备份，拒绝不同备份。
   查询的纠正回报同时写回 agent journal，避免诊断永久 unknown。
6. 动态分析来源实际返回 `scheduled_open`，旧代码误要求从未返回的 `open`：修为必须
   `scheduled_open` 且 `calendar_verified=true`，继续要求新鲜样本与确认尾部。
7. 新增 `disable-demo` 运维入口，只关闭 Demo 执行许可，不改券商事实、指令或执行代次。

## 回归与运行候选

最终安装 API 镜像配合 Windows adapter 源码及隔离 PostgreSQL 的交易回归 **104 passed**；
无 CI 操作。Ruff、`git diff --check` 通过。两位独立 Standards/Spec reviewer 定向复核，
发现的迟到取消恢复、备份中断幂等性 P2 已修复，无剩余 P1/P2。
前阶段 QuoteClock 原生14项和手机浏览器矩阵证据仍见 `../preopen/`，本轮未重复声明真机验收。

API/交易 worker 最终镜像：
`sha256:73c95b2896518b9f5bbc02f4344fc7a6a0cfb13e6b3b55571c11e8300e452f0d`。
Web 保持前阶段 `sha256:f5ed8c14207a78e5899e1a981abc14ccb563d320aa136c9f1ffefe103cad03a6`。
其余 `mw-dev` 容器 ID、镜像和启动时刻与本轮前一致；部署及源文件/Windows hash 见
`development-deployment.json`。Backend 使用安装镜像代码；adapter 使用实际 Windows 同 hash 源码。

实际 launcher：
`/home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。
启动/定向重建：`docker compose -p mw-dev -f <launcher> up -d --no-build --no-deps api trading-worker`；
停止这两个服务用同入口 `stop api trading-worker`。不停止其他任务服务。
回退仅提取私有 `/tmp/mw-mt4-open-20261207-private/run.before-open.json` 的两个旧 image 字段，
同样定向重建，不整份覆盖配置，不回退数据/绑定/journal。
Windows 启停及恢复命令见 `adapters/mt4/ACCEPTANCE.md`；正式两个任务无自动触发器。

## 收尾与仍未完成项

最终 **12个计划全归档、32条指令全 succeeded、0订单/0在途/0 unknown**；
终端本地32份 executing、32份 result 和 journal 全保留，awaiting_result=0。
账户 enabled=false、EA PermitDemoTrades=false；临时测试图表及本轮交互任务已移除。
`final-preparation.json` 只读检查全部通过；market-ready=false 是已恢复禁用导致，
其 execution_log 是预检工具模板，不替代本目录实际券商执行矩阵。
短期登录会话在最终采样后撤销，本地及容器副本删除。

EURUSD 的现有自建历史完整来源 H4 ATR14 已在 data worker 完成：
9243个实际有效样本、initialized=true、ATR约0.00230138，见 `atr-full-origin.json`。
这证明该修订/输入版本的预热，未宣称所有品种及每个后续 H4 都已预热。
实际动态来源仍阻断：EURUSD/XAUUSD 的已审阅日历只覆盖2026-10-11至10-18，已过期；
USDCAD 缺少 profile。本轮未扩大已审阅窗口或替换用户日历、策略。

后续须补有依据的来源会话日历，再做真实条件入场、R触发保本、分批、到期组成的完整计划联验；
H4根部政策仍为显式 Demo 候选，未擅自确认原策略。真实网络丢回报故障注入仍待做；
本轮的真实 unknown 为换 ticket，已有进程重启和同 UUID 恢复，不能与丢包故障混称。
Android 真机和新全库恢复演练继续按用户决定暂缓。无实盘订单、无生产发布、无合并或正式 tag。
