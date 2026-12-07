# v2.0.20 四项质量改进：开发及验收记录

> 2026-12-07：本页冻结为历史记录。当前整合基线已到 v2.1.1，最新交付与配置事实见[整合验收](../quality-v211-20261207/README.md)。旧 PR 栈、镜像与未切换边界仅描述 12 月 6 日。

记录日期：2026-12-06，执行主机为 Ubuntu 本机 Docker；无 Unraid 开发实例。
需求基线 `v2.0.20` / `586d811004cb99ef6d04cbeed032abafec5171ef`。
[实施方案](../../plans/2026-12-06-v2.0.20-quality-improvements.md)；[Issue #155](https://github.com/hezongyi/market-watch/issues/155)。

## 代码与交付边界

| 批次 | 分支及受测实现 SHA | Draft PR | 风险与范围 |
| --- | --- | --- | --- |
| A | `feat/v2020-quality-20261206` / `aaf8305e15e03a8bd40dbd1e548e23e1a499aff6` | [#156](https://github.com/hezongyi/market-watch/pull/156)，base main | P0：CI 入口、Android 单元测试、手机回归，无运行逻辑变更 |
| B | `feat/v2020-runtime-build-20261206` / `b0f2d5a5a88e01464ca7f88d08dc5b9bc6574f26` | [#157](https://github.com/hezongyi/market-watch/pull/157)，base A | F1：安装产物身份、持久 runtime JSON 的 additive 字段；无 schema 迁移 |
| C | `feat/v2020-session-health-20261206` / `e808dc5dde439b7ae01fc9afcd3897383f838dc7` | [#158](https://github.com/hezongyi/market-watch/pull/158)，base B | F1：有限运行时段、只读摘要及手机提示；无 schema 迁移 |

本目录、额外复现脚本及 compose metadata 合同测试在独立 evidence 分支交付，base C，避免取消正在执行的 B/C 完整后端 CI。实施 PR 保持 Draft。不合并 main、不制作正式 tag、不发布生产、不提交真实订单。

MT4 集成分支 `integration/v2020-quality-mt4-20261206` 已推送供审查；受测 head `a570dcbddf89469869850d3705ccecb453e51139`。保留 MT4 提交 `f734097c689c391ae1a6fb13f76bd293c7f60c91`，集成 C 的父提交为 `20ad7202c5e5a80b5713dd1d5fca7cdf56e7ca73`。MorePage 唯一导入冲突同时保留 TradingPage 和 SessionHealthPanel。最后提交让已有 trading runtime 的角色记录出现在 health 中，没有另建交易实现。MT4 Agent 的未提交成果未纳入候选，也未修改其工作树。

## 已执行验证

| 检查 | 实际结果及范围 |
| --- | --- |
| A Docker 分类/required 合同 | 15 tests passed；错误、取消、意外跳过不会变为 required success |
| A 四条手机主流程 | login、data-workflow、symbol-search、more 全部成功；[机器结果](mobile-smoke-a.json) |
| Android | [A CI](https://github.com/hezongyi/market-watch/actions/runs/47662889630) 全绿，实际执行 assembleDebug、lintDebug、testDebugUnitTest。Ubuntu 本地 Android 下载遇 TLS 问题，未把它写为成功 |
| B/C 后端合同及静态检查 | 最终组合 117 passed，Ruff 通过；原 B 的 33 项、C 的 83 项是较早子集，不与 117 相加 |
| Docker 生命周期 | 61 tests passed；含 evidence 分支追加的逐服务 compose-build 身份合同，Ruff 通过 |
| runtime JSON 持久兼容 | 隔离 PostgreSQL 14.24 实际执行 1 passed，旧字段/未知版本不被 API 版本覆盖 |
| MT4 集成后端 | 100 passed，覆盖交易/CHF/MCP、健康、session、真实 PostgreSQL 并发和前驱迁移；3 条已有 Alembic path_separator 弃用提示 |
| 已安装镜像 | integration-1 33 passed；integration-2 30 passed；不挂应用源码、不设 PYTHONPATH，使用 python -I 读取安装包资源，metadata 与镜像标签一致 |
| 网页 | B/C 与 MT4 集成网页构建通过，mobile logs/resume/transport 通过；常规 Web CI 见下列运行链接 |
| 手机 B/C | [集成产物 More 证据](integration-mobile-more.json)：混合/未知后台版本、诊断导出、同账号重新核对、时段临期跨界、读取失败保留、恢复和退出取消通过 |
| 两份实际构建切换 | [web-build-swap.json](web-build-swap.json)：同 SHA 不同 built_at，旧文档保留原身份，候选更新识别，重新导航后采用新身份 |
| MT4 集成手机 | [data](integration-mobile-data.json)、[trading](integration-mobile-trading.json)、[more](integration-mobile-more.json) 全部通过；数据页完成许可图表精确身份接入，共 56 张数据页截图留本地 |

CI 固定运行：[A 47662889630](https://github.com/hezongyi/market-watch/actions/runs/47662889630)、[B 47663129568](https://github.com/hezongyi/market-watch/actions/runs/47663129568)、[C 47664161646](https://github.com/hezongyi/market-watch/actions/runs/47664161646)。B/C 包含完整 PostgreSQL 后端全集，最终结论以相应运行和 PR 检查为准；旧的已取消运行不作为成功证据。evidence 分支只改文档/测试，不重跑运行逻辑完整后端，CI 分类明确 backend_changed=false。

本地原始执行日志位于 `/tmp/mw-quality-{final-contracts,build-contract,pg,integration-tests,installed-tests,installed-tests2,more-final,build-swap-final,integration-full-web,integration-phone}.log`；截图保留在任务工作树 `.artifacts/browser` 及 `/tmp/mw-mobile-more`。这些临时路径不保证长期存续，本目录提交脱敏机器摘要，不提交许可库、完整浏览器状态或账户配置。

## 独立 review

固定 B 实现 `51a769b7`、C 集成 `a1bbc28f` 审查，最终修复在 `e808dc5d`。

### Standards

独立 Standards agent 发现自定义忽略目录可继承父仓库身份、跨 DST 的七天窗口可能达到 169 小时，以及离线摘要缺少旧状态标签。均修复并追加相应回归；最后复核确认无剩余 Standards findings。

### Spec

独立 Spec agent 发现同 SHA 重建候选被隐藏、同账号响应被对象引用误丢弃，以及 DST/旧摘要显示问题。均修复；两份实际网页构建切换和手机 fixture 已验证。最后复核确认无剩余 Spec findings。代码评审结论不替代尚未执行的持久实例配置应用。

两轴最终剩余 findings 均为 0；实例切换与分支保护仍有下述明确交付边界。

## 候选镜像与复现

完整 image ID、源码、built_at、OCI/任务标签见 [candidate-images.json](candidate-images.json)。任务 `mw-v2020-quality-20261206`、project `mw-dev`、purpose `acceptance`、builder `market-watch-ubuntu`。

- API 最新集成：`market-watch-api:quality-mt4-integration-2`，image `sha256:8274e1784a3245ac7699404d64a454dd3d13d97b7c99556fef6997740410f172`，源码 `a570dcbd`。
- Web 集成：`market-watch-web:quality-mt4-integration-1`，image `sha256:00a957fb8fd02bf2b19289e784b18a1998671bddf64a513f3583f2cd6e7afa56`，源码 `20ad7202`；该 SHA 与最新集成网页文件相同。shell version `4b0254b94fcd6778`。

API 常规根 Dockerfile 构建因依赖镜像网络过慢取消；实际验收采用[专用 Dockerfile](acceptance-api.Dockerfile)复用现有 MT4 的锁定依赖层，删除旧源码、复制完整新应用并重新 pip install。`requirements.lock` 在基础镜像和集成源码中 SHA-256 均为 `1cffdb4a766641f42136bf7b0f997bc2a03569baac59a1b4033e686b1bd210b3`。这证明新应用的安装产物，不声称已完成从空缓存重新下载依赖。Web 使用常规 `web/Dockerfile` 完整构建，许可图表只在私有本地构建上下文。

构建命令形态如下（此前通过任务工作树脚本实际执行，不覆盖宿主已安装 mw-docker；重建会产生新的 built_at/image ID）：

```bash
MW_INTEGRATION=/home/quant/repos/market-watch-quality-mt4-integration-20261206
MW_EVIDENCE=/home/quant/repos/market-watch-quality-evidence-20261206
python "$MW_INTEGRATION/deploy/ubuntu/mw_docker.py" build \
  --repo "$MW_INTEGRATION" --task mw-v2020-quality-20261206 \
  --project mw-dev --purpose acceptance --component api \
  --file "$MW_EVIDENCE/docs/verification/v2020-quality-20261206/acceptance-api.Dockerfile" \
  --tag market-watch-api:quality-mt4-integration-recheck
python "$MW_INTEGRATION/deploy/ubuntu/mw_docker.py" build \
  --repo "$MW_INTEGRATION" --task mw-v2020-quality-20261206 \
  --project mw-dev --purpose acceptance --component web \
  --tag market-watch-web:quality-mt4-integration-recheck
```

额外真实产物验收脚本为 `web/tests/mobile-build-update.browser.cjs`。需 `MOBILE_OLD_DIST` / `MOBILE_NEW_DIST` 指向两份实际完整产物；脚本自己提供 fixture HTTP，不接真实账户。示例在既有 Ubuntu browser 容器中执行：

```bash
MOBILE_OLD_DIST=/workspace/.artifacts/web-old \
MOBILE_NEW_DIST=/workspace/.artifacts/web-new \
node tests/mobile-build-update.browser.cjs
```

Chromium 运行依赖复用私有 browser image 和 `/tmp/mw-mt4-browser-extra`，需 LD_LIBRARY_PATH=/extra、host network 和 256m shm。禁网络会让 navigator.onLine=false，缺少 NSS 会令 Chromium 无法启动，二者不作为产品故障。

## 持久 mw-dev：只读核验，未切换

入口 <https://quant.kookvv.com:8443/m/>；Ubuntu 本机 HTTPS 18443，project `mw-dev`。持久命令为 `mw-dev status`、`mw-dev up`、`mw-dev stop`；launcher 实际读取私有 `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。本任务没有对其执行 up/stop，没有切换应用镜像、更新时段配置或迁移开发库。

切换前只读盘点 API/trading-worker 为旧 MT4 `3565e2e38035…`（source ee9f18c6），Web 为 `d0bc9f5c116f…`（source 29033698）。market/data/notification 仍是各自较早镜像，不能宣称统一为新候选；TLS、ntfy、APK 挂载和私有代理原样保留。运行状态可能继续被 MT4 session 改动，任何后续切换必须重新读取实际镜像和 launcher，不能直接采用本次快照覆盖它。

[官方时段证据](session-evidence.md)与[只读配置预演](session-config-preview.json)：实际 9 个完整身份目标，原配置 expired=2、missing=7；候选 valid=9。预演在只读事务运行，没有建立 demand、写历史或规则。私有账户绑定输出位于 `~/.local/share/market-watch-quality-20261206/session-profiles-candidate.json`（0600），`configuration_applied=false`。

审核窗口 `[2026-12-06T00:00Z, 2026-12-13T00:00Z)`，最迟 12 月 12 日 UTC 重新核对。若切换晚于窗口，重新取官方证据并生成有限新窗口，不续用过期候选。

当前另一 MT4 agent 仍有未提交变更。AGENTS.md 要求“需要协调其他 session 时…由用户协调并发”；切换会中断现有 WSS/trading session，已提出协调问题，未获回复前保留实例。因此 B/C 持久 R1 和 C 配置实际生效尚未完成，集成镜像/fixture/只读预演不冒充此项验收。后续切换应先留存私有 launcher 和精确旧镜像引用，合并配置并核对所有消费 Settings 的必要进程一致性，再使用同一 launcher 定向 `up -d --no-build --no-deps <服务>`；回退恢复该次留存的 launcher 后定向重建同一服务。不得全量 compose up 或覆盖另一 session 新成果。

隔离测试 PG 使用 `mw-v2020-quality-pg` 容器、`mw-v2020-quality-tests` 网络及同名 PG volume。结束后可停止本任务 PG，保留 volume 与候选，任务尚未退役；不做全局 prune，不删除永久数据。

## GitHub 分支保护

只读核验 strict backend/web/compose，App 15368、enforce_admins 保持，未更改保护。新增 android required context 已通过 A 的真实 CI，但追加保护须待用户授权 A 合并且 main 产生该 context。本任务明确禁止合并，所以“CI 代码已完成”与“main 保护已生效”分别报告。Android 真机清单及全库备份恢复不作为本次新增前置要求。
