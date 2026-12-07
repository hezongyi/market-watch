# MCP 交易闭环验收（2026-12-07）

本次验收使用 Ubuntu `mw-dev`、独立 CHF Demo `win-think-mw-demo-20261206`，
不涉及生产或真实账户。用户明确委托本次计划批准，批准通过临时登录会话/CSRF完成，
不把该步骤写成 Android 真机点击。

## MCP 接入

- Streamable HTTP over HTTPS：`mw-dev` `/mcp`，协议 `2025-11-25`。
- 实际发现 8 个交易工具：5 个只读查询、3 个写入工具；MCP 没有批准工具。
- 交易 Agent 仅有 `trading:read`、`trading:write`，Grant 精确绑定该 Demo 账户。
- 账户身份为 demo/CHF/`win-think-mw-demo-20261206`；行情、规则、USDCHF 换算和完整快照均来自实时桥接。
- 客户端拒绝其他账户、未知工具和重定向；单连接复用 initialize/discovery，串行调用间隔至少1.3秒。

## 真实闭环

验收计划固定为 EURUSD 0.01 手，账户累计风险上限 5 USD，6 个已批准步骤：

1. 市价买入，带初始 SL/TP；
2. 修改 SL/TP；
3. 平仓；
4. 远价 `buy_limit`；
5. 修改挂单价格和保护；
6. 撤销挂单。

首笔开仓指令在一次 MCP 会话错误前已经由券商确认，返回真实 ticket `34616087`、
真实成交价和 SL/TP。客户端错误触发停止保护，没有重发开仓；随后使用同一批准版本和原始
幂等 key 恢复查询并完成其余五步。第二张挂单 ticket 为 `34616097`。

最终结果：6/6 指令 `succeeded`，计划 `archived`，账户 0 订单、0 在途/unknown；
所有重放均返回原 command UUID，没有重复开仓。最终账户和 EA 交易许可均关闭，bridge、EA、
broker 保持在线，后端快照完整新鲜。

## 限流和边界

第一次执行因每步重新 initialize/discovery，触发凭据默认 60 次/分钟额度，在首笔成交后停止；
该故障没有造成重复订单。后续客户端改为单连接复用并串行限速，读回与防重检查通过。
不调整服务端额度、不创建凭据绕过限流、不自动重试有副作用的写入。

实际原始响应及 UUID 证据保存在本机受保护目录：
`/tmp/mw-mcp-trading-20261207-evidence/`。私有配置、token、会话和完整响应不提交仓库。
客户端和使用手册见 `scripts/trading_mcp.py` 与 `docs/runbooks/trading-mcp-agent.md`。

这次完成 MCP→批准→执行→结果回查的模拟闭环；Android 真机点击、原 H4 根部策略语义、
全库恢复和生产部署仍是独立边界。
