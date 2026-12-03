# 开发实例成果收口（2026-12-03）

## 目标与基线

用户认可“将已部署开发成果整理成一个 Draft PR，确认覆盖后替代 #147，再由用户决定合并，生产发布另行授权”。本文件为本次 Issue 草案和收口验收依据。

- main 基线：`f6ce9d335b215c1628ae95dee2c5942ecb97f507`，已合并 PAIO PR #148。
- 成果来源：`fix/managed-health-20261123` 的 `46d294332003e02dd5afc25c3dbd509a9740c5e8`。
- 工作分支：`feat/dev-closeout-20261203`。来源已包含 main，可快进保留原始提交及既有集成结果。
- 开发运行主机：Ubuntu 本机 Docker `mw-dev`，业务数据库沿用既有 Unraid 开发数据库；不创建 Unraid 测试实例。

## 收口范围与要求

1. 完整保留 #147 的六个提交：前日高低一次性突破模板、图表双边界、最终收盘确认及旧配置兼容性。
2. 保留后续告警瞬时故障通知处理、事件定位与标记切换、告警参考价格及统一显示时区。
3. 保留手机报价渲染与通知同步性能优化。
4. 保留 OANDA 持续延迟检测、同账户真实 REST 报价接替，以及成功空确认窗口的恢复推进；不伪造 tick、K 线或源时间。
5. 保留股票日线晚发布复查、历史基线轮换锁顺序与固定价格告警保护。
6. 将 12 月 1 日 XAUUSD 代理事件写成脱敏记录；代理私有配置、凭据、许可库和浏览器完整状态不提交。
7. 对比最终源码与实际运行服务，完成最终回归、PR CI、自审、独立 Standards/Spec review 及开发实例只读复核。
8. 新 PR 必须包含 #147 的原始提交并能与最新 main 合并，才关闭被替代的 #147；不删除其分支或历史。

## 风险与最小检查

分类 **F1**：涉及告警结算、行情恢复及历史维护等重要后台链路。相对 main 无 schema 迁移；部分可选告警持久配置存在既有版本降级边界，参见原验收记录。

- 本地检查：diff、变更 Python Ruff、受影响后台功能回归、隔离 PostgreSQL 并发/兼容回归、前端构建与关键状态/浏览器回归。
- CI：仓库现有完整检查，不以旧 #147 的绿灯替代新 PR 结果。
- 开发复核：认证 HTTPS、逐品种报价和确认前沿的重复采样、页面行为、实际镜像/源码一致性、服务及真实告警配置保留。
- 单元/故障测试只能使用隔离数据库；持久开发库只读，不发送测试通知、不创建或改写真实规则。
- 已部署应用源码与本次候选一致时，复用实际镜像和已有部署，避免无意义重启；若修复 review/测试发现的问题，必须重新核对并验收相关服务。

## 原始需求与验收依据

- [前日高低模板](../verification/previous-day-alert-20261120/README.md)
- [告警瞬时故障](../verification/alert-interruptions-20261120/README.md)
- [事件定位](../verification/event-location-compact-20261120/README.md)
- [参考价格和时区需求](../plans/2026-11-21-mobile-alert-price-timezone.md)及[验收](../verification/2026-11-21-mobile-alert-price-timezone/README.md)
- [手机性能](../verification/mobile-performance-20261123/README.md)
- [OANDA 恢复](../verification/eurusd-live-recovery-20261123/README.md)
- [历史维护与轮换](../verification/managed-health-20261123/README.md)
- [XAUUSD 代理事件](../verification/oanda-egress-20261201/README.md)

## 完成与停止边界

交付一个覆盖上述成果的 Draft PR、最终验证证据、旧 #147 的替代说明。不得合并到 main，不创建正式 tag、不发布生产、不删除永久数据和其他任务资源。合并前按 AGENTS.md 向用户报告候选与证据并等待本次明确授权。
