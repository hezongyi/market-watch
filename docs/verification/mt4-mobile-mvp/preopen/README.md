# 开市前工作阶段（2026-12-06）

用户本阶段要求先完成开发和本地验证，暂不关注 PR/CI；本阶段没有提交、推送、更新 PR 或操作 CI。
变更保留在同一独立工作树。开发入口仍为 https://quant.kookvv.com:8443/m/，Windows 为 win-think。

范围和操作手册：[adapters/mt4/ACCEPTANCE.md](../../../../adapters/mt4/ACCEPTANCE.md)。

## 已完成

- control.ps1：精确归属的 Start/Stop/Restart/Status/Diagnose；真实 Windows 完成 Stop→Start→重复Start→Restart→Diagnose。
  Stop后0执行者、启动后1执行链（venv redirector+interpreter）；错误任务名被拒绝且journal未改。
- 脱敏诊断：身份匹配、文件心跳、真实报价/FX新鲜度、订单数、未完成journal和EA持久文件数量。
  不输出登录全号、token、命令行或原始交易回报。
- 原生 QuoteClockTest EA真实执行：先12项/1失败，修正无效Bid/Ask后旧新鲜标志残留，补恢复回归，
  最终14项/0失败。测试临时图表已移除、桥接EA重新编译重载，原MT4未改。
- 完整计划模拟：USD/CHF × 同ticket/新ticket四组合；一个固定批准版本，6条执行、0剩余订单、archived。
  覆盖丢回报、持久backend/agent/broker重建、unknown冻结、只查询恢复、保本、原份额分批、到期撤单和正面证据归档。
- 真实启停演练发现一次无效HTTP握手导致agent退出，增加InvalidMessage重试；身份/协议错配仍fatal。
- acceptance只读工具：HTTPS GET、精确账户/绑定、本地诊断新鲜度、合约/报价/汇率/journal检查；
  区分周末准备通过与可执行条件，不启用交易。报告包含未执行的券商验收模板。
- 手机金额显示两位小数、精确十进制舍入；报价仅去补零，不更改计算/提交的原字符串。
  历史费用/盈亏标原币；原有禁用/异常、幂等和抽屉流程保持回归。

## 验证记录

本地Ubuntu Docker回归61 passed（含完整计划四组合）；之后扩展握手类型及诊断/预检检查的定向复核见本目录最终记录。
Ruff通过。UI build:ui及金额边界检查通过，375/412、深浅、100%/150%字体验收通过且需保留本轮截图。
实际运行证据、最终镜像和只读页面检查在阶段收尾追加。

未完成的交易验证仍明确保留：真实券商成交/保护/部分平仓ticket行为、实际动态来源预热。
H4根部策略不擅自定稿，Android真机清单及新全库恢复演练仍暂缓。账户/EA交易保持关闭、无真实订单或生产操作。


## 阶段最终结果

- 最终本地交易全选回归 **68 passed，33.35s**；Ruff与git diff --check通过。
- [真实原生红灯](native-clock-red.json) → [修复后14项全过](native-clock-green.json)。
- [Windows最终启停循环](windows-control-cycle-final.json) 与 [运行源码hash](windows-candidate-hashes.json)。
  task action复核已改为唯一精确名称、受限PowerShell和完整参数匹配；实际再跑cycle通过。
- [真实只读准备预检](preflight-preparation.json) 全部准备条件通过；
  [market-open模式](preflight-market-closed.json) 正确退出3、ready=false，报价/FX仍不新鲜且交易关闭。
  全计划分页、排队指令及运行中计划检查已补齐，包含后页accepted回归。
- [CHF换ticket连续轨迹](lifecycle-CHF-new-ticket.json)；同目录另三组合均0剩余订单、6执行、archived。
- [浏览器夹具](proof.json) 覆盖8种布局组合及表单/异常/返回/幂等/离线；
  [真实安装Web只读截图](dev-preopen-readonly-412.png)、[只读证明](dev-preopen-browser-proof.json)通过，亲自检查截图。
  短期验收登录会话已从DB撤销，容器及本地私有auth文件已移除。
- 两项独立复核提出的P2（旧排队指令漏检、任务action子串匹配）均修复并复核，无剩余P1/P2。

Web已定向更新为镜像
`sha256:f5ed8c14207a78e5899e1a981abc14ccb563d320aa136c9f1ffefe103cad03a6`。
这是 **f734097c基础上的未提交工作树候选**，不能把基础commit误认为包含这些修改。
[精确部署与源码hash](development-deployment.json)记录候选和回退镜像；本次仅替换Web，
API/trading/data/notification/market/TLS/ntfy的容器ID、镜像、启动时间均未变。
Windows已部署本轮agent、control、诊断和重新编译的QuoteClock；未启用交易。
新acceptance工具通过只读源码挂载运行，尚未随API镜像安装；其服务端API未变。

回退仅恢复私有run.before-preopen.json里的services.web.image字段，再以实际持久run.json
执行Compose up -d --no-build --no-deps web；禁止整份覆盖配置、回退schema或删除交易证据。
详细启动/停止和开市步骤见操作手册。

本阶段没有提交或推送Git，没有更新PR、触发或追踪CI；阶段完成后再集中提交和CI。
不能据本阶段完成宣称真实Demo券商订单验收完成。
