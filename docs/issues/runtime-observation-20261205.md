# main Android CI 与持续观测异常排查

用户认可继续排查合并后 CI 和观测异常；Android 真机清单暂缓，备份及恢复能力核查仍排除。
基线 `main / v2.0.19 / fea467444e4a3408451c452080a6fd28bfb1befa`。

## 范围及最小检查

P0：现有 CI action 启用 Gradle 缓存，另整理诊断与当前状态；不修改 Android 应用、
API、行情 worker、数据库 schema、依赖版本、会话配置或真实规则。
只需本人自审、diff、Ubuntu Docker workflow/运维检查和 PR CI，不重建应用或部署实例。
源码改动不绕过编译/lint、不隐藏失败、不增加重试 action 或第三方仓库。

## 验收

- 保存 main 原失败日志，区分下载失败和源码错误；同 SHA 定向重跑失败任务。
- 缓存按当前 Android 构建输入分键，保留完整 assembleDebug/lintDebug。
- 按黄金错误区间关联确认前沿、世代和运行日志，区分错误采样数与实际事件数。
- 记录会话 unknown 的配置原因，不用成功空响应或周末常识伪造已验证会话。
- 观察容器继续至原截止时间；真机保持暂缓，不把本次诊断写成长期验收完成。

结果见[排查记录](../verification/runtime-observation-20261205/README.md)。

## 下一项边界

刷新有限期运行会话配置需要重新核对当前账户适用的供源时段、边界分钟及 NZD 特例；
不能直接延长 10 月的 reviewed_end 或将普通外汇规则复制到全部品种。
本次已完成原因分析，未改变采集调度或将 unknown 强制改为 closed。
