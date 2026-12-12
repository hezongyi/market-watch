# 四项质量 PR 对齐 v2.1.0 的合并建议

调查日期：2026-12-07。这里只完成只读调查和隔离工作树试合并；未更新远端 PR、未合并 main、未创建正式 tag、未部署。

## 固定事实

- 最新 main 与附注标签 v2.1.0 解引用均为 `3022a27f648ba306c5dddc27603bc8c3d6eedfc2`，main CI [47768338969](https://github.com/hezongyi/market-watch/actions/runs/47768338969) success。
- 需求原基线 v2.0.20 / `586d811004cb99ef6d04cbeed032abafec5171ef` 保留，集成基线更新为 v2.1.0；不重写原验收记录。
- 四个 PR 均 open / Draft：A #156 `aaf8305e`，B #157 `b0f2d5a5`，C #158 `e808dc5d`，证据 #159 `c83062af`。base 依次为 main/A/B/C。
- 新 main 已合入 #154 的 MT4 全部已提交成果、交易 PG 隔离 CI、交易手机回归及 `live_session_review.py` 三品种后台日历到期通知。
- 实际 mw-dev API 容器 env 的脱敏只读核验：EUR_USD / USD_CAD / XAU_USD 均为 revision `oanda-sg-reviewed-20261207-through-20261214`，窗口 `[2026-12-07T00:00Z,2026-12-14T00:00Z)`。原 12 月 6 日 expired=2/missing=7 只作历史，不能套作今日事实。
- 分支保护仍 strict backend/web/compose，App15368。android 尚未加入。

## 试合并方法与结果

在独立 detached worktree `market-watch-quality-merge-analysis-20261207`，固定 main 后，对每个候选执行 `git merge --no-commit --no-ff SHA`，记录冲突后 `git merge --abort`；没有提交合并结果或改远端分支。下表 B/C/证据都是累积候选与 main 的试合并结果，不声称通过了运行测试。

| 候选 | 文本冲突 | 仍需处理 |
| --- | --- | --- |
| A #156 | 无 | 保留 main 的 trading_test PG 环境/建库步骤、mobile-trading-format 和 mobile-trading 浏览器回归；叠加 Android required 与四手机流程后重跑 CI |
| B #157（含 A） | 无 | 加入已有 trading runtime 的 health 输出，验证 trade/market/data/notification 各自 metadata；自动合并成功不证明该需求已覆盖 |
| C #158（含 A/B） | `scripts/oanda_live_sessions.py`、`web/src/mobile/MorePage.tsx` | 生成器保留九品种/NZD UTC closures/实际 UTC 七天约束；MorePage 同时保留 TradingPage 和 SessionHealthPanel，及交易脏表单/忙状态/全高抽屉/深链接 |
| #159（含 A/B/C） | 同 C | 归档独立脚本/compose 合同仍有价值，但 current-status/versioning/摘要必须按 v2.1.0 重写当前事实；旧镜像和 JSON 仅作历史 |
| 昨日集成分支 a570dcbd | 生成器冲突 | 它没有最新 MT4 后续提交和提醒；不将旧集成镜像当当前候选。仅参考其中 trading_runtime health 的小补丁 |

B 的 `web/src/mobile/health.ts` 已兼容 trading_runtime，但 B 的 `/api/health` 没有返回它。需要在有条件启用时用 `runtime_health(db, ("trading_management",))` 返回已有角色；不改 trading worker 所有权/心跳。可参考 a570dcbd 的单文件提交，不能把整个旧集成分支当升级包。

## 推荐方式：保留四个 PR，merge commit 顺序整合

保留原审查范围与提交身份，不重开大 PR，不强推 rebase 重写这条已有交叉 merge 的栈。使用普通 merge commit，让上一层的提交成为 main 的真实祖先，减少后续 PR 重复展示旧改动。

1. 将固定最新 main 整合进 A 工作分支，核对 CI 合同和交易回归保留，跑 A 最新 CI。不要直接采用昨天的绿色运行作为新集成证据。
2. B 吸收更新的 A，补 trading_runtime 输出与对应兼容回归；跑最新 CI、Docker 安装包/构建身份/运行 JSON 兼容检查及相关独立 F1 review。
3. C 吸收更新的 B，处理上述两个冲突，更新运行手册的四品种白名单说明为实际九品种支持边界。重核当前实际目标集合；先生成脱敏预演，不覆盖已有三个 profile 的新 revision/窗口。
4. 保留 main 的后台通知模块、持久通知 ID、续期抑制与投递前检查。C 的面板是按当前目标读取的 UI 状态，已有提醒只针对三个 MVP 品种：两者同时存在，不额外启用另一条通知链，也不擅自把后台提醒扩大为九品种。扩展通知覆盖需另列需求。
5. 证据分支吸收更新的 C，更新 current-status/versioning 和验收 README 的当前层，保留原日期的历史 JSON。新记录写最新集成 SHA、镜像、实际配置与 CI。保留 compose metadata 测试及真实旧/新构建切换脚本，它不是纯文档 PR。
6. B/C 最终候选在 Ubuntu Docker 完成适用检查和 mw-dev R1。部署前重新盘点当前实例及并发，不能从 MT4 已合入 main 推断其会话一定空闲；保留已有日历提醒服务和全部 MT4/凭据/代理/通知/APK配置。没有真实交易测试必要，不重做实单或故障注入。
7. 证据齐全后再请求当次合并授权。获准后顺序合并 #156 → #157 → #158 → #159；每合一层，把下一层 base 指向 main，按 strict 分支保护同步最新 main 并等待新 checks。不要在不同层之间混用 squash、rebase 和普通 merge。
8. A 进入 main 且 main CI 实际产生 android context 后，按已明确授权的保护设置范围追加 android，保留 strict/App绑定/enforce_admins。正式 tag、生产发布另行授权，不改变 v2.1.0 标签。

也可以将 #159 的测试/历史证据整理进 C 后用三个 PR 交付，但必须先迁移全部有用内容并标注 superseded，再关闭 #159。当前四个 PR 边界清楚，减少一个 PR 的收益有限，保留四层更少改动。

## 最小验证与停止边界

- A：实际 Android assemble/lint/unit tests、CI 分类/required 合同、四手机主流程；继续执行 main 已有交易格式/浏览器测试。
- B：构建上下文 metadata、实际安装镜像无源码/PYTHONPATH读回、API/market/data/notification/trading 混合旧新身份、诊断导出隔离、两份实际 Web 产物切换、PG additive JSON 与 boot/owner 防护。
- C：live_session_health/live_session/confirmation_session/market_calendar，加 main 新增 test_live_session_review 与交易输入/预检查兼容；三品种续期后旧提醒抑制及状态面板共存，禁止扩大真实投递。
- 当前库迁移 head 以 v2.1.0 的 `bg60_trading` 为依据，不回用旧 bf59 当前假设。B/C 无新迁移，不对持久库重复跑破坏性迁移测试。
- #159：61 生命周期合同中的新增 compose 项、实际构建切换脚本、链接与文档当前事实检查。
- 常规检查/验收在 Ubuntu Docker；资源冲突或其他会话使用 mw-dev 时仅暂停对应切换，由用户协调。CI 整合后失败应定位修复，不能仅把旧绿灯贴到新提交。
- 分支同步/PR更新可在后续实施授权范围进行；本文没有实施它们。main 合并、正式tag、生产行为不从“分析怎样合并”推断授权。
