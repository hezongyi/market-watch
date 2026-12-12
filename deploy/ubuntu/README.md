# Ubuntu Docker 构建与资源生命周期

## 选择验收环境

按 [AGENTS.md](../../AGENTS.md) 选择检查。轻量文档改动通常无需启动服务。常规业务验收复用 **持久开发实例 `mw-dev`**。只有需要隔离的测试才新建项目。

### 持久开发实例

1. 先用 `mw-dev status` 核对运行主机、Compose project、端口与资源余量。对照容器标签、实际镜像 ID、挂载和启动器读取的配置，核实候选包含同一服务上其他尚未合入的改动。有冲突先协调，不停止其他任务。
2. 用 `mw-docker` 标记本次 task、实际 project 和 `development` 用途。保留数据、凭据、供源、通知、下载挂载和未涉及服务。兼容更新记录旧镜像与配置回退方法，无需重复全库备份。迁移先在隔离库验证兼容性和回退。
3. 同步持久启动配置，使用核实过的 Compose 参数和 `up -d --no-build --no-deps <服务>` 定向更新。涉及交易时核对更新前后的账户权限、已有计划、订单及未决命令。禁止清表重放。
4. 核对新镜像和实际业务结果，记录主机、入口和未验项。先检查脚本副作用，[development_smoke.py](development_smoke.py) 会刷新目录并请求发送测试通知。只读验收时跳过这些写入。

整组启停入口为 `mw-dev up` 和 `mw-dev stop`。验收后保持运行，**不得对持久项目或其数据库执行 preview reset、retire、删卷或重新灌入种子数据**。

### 隔离测试

破坏性测试、故障注入和恢复演练使用独立 project、网络、卷、数据库、凭据与端口，隔断真实交易和通知出口。按需复用同一任务的隔离卷。破坏性迁移或灾备验证必须实际恢复、核对数据并演练回退。迁移来源在备份、镜像和恢复结果核实前保留。

运行前核对端口、内存、磁盘及并发负载，按余量安排错峰。下文的 R1、R2 和 D1 等是隔离工具与[历史方案](../../docs/development-acceptance-release-efficiency-plan-20261015.md)中的环境和数据集名称。

## Runtime 切换前检查

切换到监督式 market/data/notifications 运行组前，在 Docker 宿主机执行只读检查。新 project 和本次迁移清单中核实过的旧 project 都必须显式列出；不要将用户名单外的项目当作旧部署。

```bash
python deploy/ubuntu/runtime_preflight.py \
  --project market-watch-v2 \
  --legacy-project market-watch-v1
```

命令只查询运行中的 Compose 容器，不会停止、重启或修改资源。旧 API 或已知旧后台调度容器存活时返回 1 并列出 project/service/container；Docker 查询失败时返回 2，不能继续切换。PostgreSQL、web 等非调度服务不阻塞检查。旧运行心跳只作为辅助诊断，残留心跳不阻塞，已知存活容器也不会被过期心跳放行。该检查不能防止检查后旧部署被重新启动；切换时仍须收口旧启动入口与重启配置。

本工具只连接 Ubuntu 本机 `/var/run/docker.sock`。Unraid仍为生产环境，不使用本工具创建开发/验收实例。所有构建明确指定专用 `market-watch-ubuntu` builder。

`ops.lock` 串行执行工具的资源变更命令（包括 preview 启停），命令结束即释放。多个运行中的实例仍共享宿主机资源。

## PostgreSQL 验收基线

维护中的开发和验收 Compose 使用 PostgreSQL 14.24，固定引用 `postgres:14.24-bookworm@sha256:993166bee3ea12e2baa70f47efe7ba4a191b3e92f44f9767eaefbb6194f53872`。持久开发实例的运行期 healthcheck 每15秒执行轻量 `pg_isready`；版本与 JIT provider 深度检查由本次迁移/应用启动的新连接门禁实际执行。其他验收配置仍可在 healthcheck 查询版本与 JIT。不能仅凭轻量健康状态或镜像标签宣称基线通过。应用侧设置 `ALERTS_DATABASE_EXPECTED_VERSION=140024` 后，每个新连接也检查实际服务器版本与 JIT 能力；SQLite 或其他版本会拒绝连接。基线更新必须同步 Compose、检查值及工具镜像白名单，不能自动跟随可变标签。

`pg_jit_available()` 在当前连接 `jit=off` 时也返回 false。验收检查会临时允许 JIT 探测 provider，再恢复连接的继承或显式策略；这一探测会加载 LLVM，仅用于验收。生产和旧版本回滚不配置 `ALERTS_DATABASE_EXPECTED_VERSION`。

根 `compose.yaml` 使用 **postgres14-data**。保留旧 PG17 容器及 **postgres-data** 卷，不复用旧卷或原地降级。未经明确批准不得升级 PostgreSQL。

JIT 应用默认 `inherit`，可选 `on` / `off`，兼容旧 `true` / `false`。继承会保留数据库、角色、URL 和 `PGOPTIONS` 的设置；显式模式仅改变该应用连接的 JIT，不覆盖已有 `search_path`、`statement_timeout` 等参数。配置及连接回归入口见 [JIT 策略交付](../../docs/pg-jit-policy-implementation-20261015.md)。

## 已安装组件

- 用户级 Buildx：`~/.docker/cli-plugins/docker-buildx`（Ubuntu官方 `docker-buildx`包）。
- 专用BuildKit：`market-watch-ubuntu`，Docker容器 `buildx_buildkit_market-watch-ubuntu0`，独立volume `buildx_buildkit_market-watch-ubuntu0_state`。
- GC设置：[buildkitd.toml](buildkitd.toml)：回收目标8 GiB、保留约1 GiB热缓存、尝试保持主机20 GiB空闲。属于回收阈值，不是磁盘硬配额；构建运行期间可临时超过目标。
- `mw-docker`构建、归档、清理和监控命令；`~/.local/bin/docker`只拦截Market Watch范围的无归属构建，其他Docker命令透传。Market Watch `compose up`自动加`--no-build`。

builder默认选中可以防止普通构建继续使用legacy builder，但不能自动补上任务标签，所以应通过`mw-docker`构建。绝对路径`/usr/bin/docker`可以绕过用户wrapper；本规则是协作入口而非权限隔离。旧worktree中的脚本若显式调用这个绝对路径，需要更新。

## 构建

以下示例用于独立验收项目，在对应的 Market Watch 工作树内执行。

```bash
mw-docker build --repo . --component api --tag market-watch-api:issue-42 \
  --task mw-issue42 --project mw-issue42 --purpose acceptance
mw-docker build --repo . --component web --tag market-watch-web:issue-42 \
  --task mw-issue42 --project mw-issue42 --purpose acceptance
```

web 使用仓库根 context 和 `web/Dockerfile`，合并图表原生适配器与 React 业务界面。`advanced-host/charting_library` 必须在本机准备固定版本许可库；构建在 staging 应用指纹补丁，不修改来源库。CI 的 `build:ui` 只验证公开业务资源，完整图表构建与浏览器验收在 Ubuntu 私有候选中执行。

默认将本机已有基础镜像临时导出为OCI输入，按digest交给BuildKit；构建结束删除临时输入，不长期保留镜像tar。这样无需再次访问Docker Hub。基础镜像缺失时明确失败，先在Ubuntu导入/拉取；网络可用时可显式使用`--base-source registry`。ARG形式的FROM和inline Dockerfile需使用registry模式。

`--purpose`可选development、acceptance、release、rollback。开发/验收默认保留7天（`--retain-days`），正式/回滚版本永不由自动清理删除。任务记录有明确结束状态，没结束的任务即使过期也不会清理。标签包含task、project、commit、工作树dirty状态、built-at、expires-at；标签不含凭据。现有镜像标签若属于其他任务、正式/回滚用途或未登记归属，拒绝覆盖，需选择新的任务标签。构建参数不可传密码或token。

Compose构建会给所有buildable service注入同样的标签，继续使用原来的构建参数/配置：

```bash
mw-docker compose-build --repo . --task mw-issue42 --project mw-issue42 \
  --purpose acceptance --env-file /private/issue42.env \
  --file compose.yaml --file /private/issue42.override.yaml
# 端口/网络/volume必须与其他任务隔离；构建后禁止再次隐式构建。
docker compose --env-file /private/issue42.env -p mw-issue42 \
  -f compose.yaml -f /private/issue42.override.yaml up -d --no-build
```

更换项目请使用新的task；已结束任务不能复用。只有本机许可库已准备完整时才构建完整 web。已有Dockerfile保持依赖安装在源码COPY之前；本次不修改应用、数据库结构及图表资源产物。

## 轻量验收与任务 PG 复用

以下命令仅用于隔离项目。构建使用现有 `mw-docker build`，preview 显式运行工作树脚本。先核对安装版差异，避免覆盖主机工具。脚本解释器需要 `argon2-cffi`（见锁定依赖），UI 另需 `openssl`。将 `PREVIEW_PORT` 设为已核实空闲的本机端口。

```bash
# 从本任务 worktree 执行；先只读检查现有 project/端口、磁盘和内存。
mw-docker build --repo . --component api --tag market-watch-api:issue-42 \
  --task mw-issue42 --project mw-issue42 --purpose acceptance
python3 deploy/ubuntu/mw_docker.py preview prepare \
  --task mw-issue42 --project mw-issue42 --repo . \
  --api-image market-watch-api:issue-42 --port "${PREVIEW_PORT:?请选择空闲端口}"
python3 deploy/ubuntu/mw_docker.py preview up --task mw-issue42 --project mw-issue42
python3 deploy/ubuntu/mw_docker.py preview status --task mw-issue42 --project mw-issue42
python3 deploy/ubuntu/mw_docker.py preview stop --task mw-issue42 --project mw-issue42
# 再次 up 复用同一 PG volume、凭据和用户写入，不重复覆盖种子。
```

首次使用前需已有本地固定 PG14.24 和 Nginx 镜像（digest 见脚本）。`up` 不自动 pull 或 build。默认 R1 包括 PG、API 和 64 MiB Nginx 网关。仅网关发布 `127.0.0.1:${PREVIEW_PORT}`，PG/API 仅连接 internal 网络，后端无默认出网路由。默认禁用通知、Yahoo 和 OANDA stream，连接 JIT 为 `inherit`。API-only 使用 HTTP，UI 使用 HTTPS。

私有状态保存在 `~/.local/share/market-watch-docker/previews/<TASK>/`，包括 `preview.json`、`credentials.json`、`compose.json`、固定 seed、启动时固定实际 image ID 的 `run.json` 和脱敏的 `last-run.json`。目录 0700、凭据 0600；登录密码从私有文件本地读取，不提交或粘贴到 PR。相同参数再次 `prepare` 不改文件；参数变化拒绝覆盖，使用新 task，或在原 tag 下重构建同任务镜像后 `up`。种子文件变化应新建 task，不静默改已有 dataset。

需要 UI 时在 `prepare` 追加 `--web-image market-watch-web:issue-42`；唯一 HTTPS 端口由 `--port` 指定，只绑定回环。证书保存在任务私有目录。按需追加 `--worker chart-history` 等，最多三个必要 worker。完整 R2 参见 `single-frontend.acceptance.yaml` 与本任务验收记录。

```bash
# reset 默认只展示计划；显式 apply 在同一 PG 中新建任务数据库。
python3 deploy/ubuntu/mw_docker.py preview reset --task mw-issue42 --project mw-issue42
python3 deploy/ubuntu/mw_docker.py preview reset --task mw-issue42 --project mw-issue42 --apply
```

重置先停本任务写入者，保留旧库和 volume，记录 `reset_history`，对新库 migrate/seed 后才启服务；失败时保留新旧库且不启动写入者，修正后重试 `up`，不要手工删卷。旧库仍可通过任务 PG 导出，**目前不提供一键切回旧库**。普通 `up` 可能执行新镜像的迁移，并非数据库回滚；包含 schema 的改动必须另做迁移兼容验证。重复 reset 会占用额外空间；退役归档覆盖所有非模板数据库，不能只备份当前库。

当前 D1 是固定时点、四个合成品种、M1/H1 各 720 条的生成器，共 5760 candles 和 5760 published bars。首次生成、后续按 dataset marker 复用；未知 candles 或不同 marker 拒绝覆盖。它只支持功能 smoke，不能代表完整交易日历、实时供源、D2/R2 或生产规模。

资源上限：API-only R1 常驻合计 1088 MiB / 0.65 CPU，UI 另加 128 MiB / 0.1 CPU；PG/API/worker/网关均有内存、CPU 和 10 MiB × 3 日志轮转。启动保守门槛为可用磁盘 ≥23 GiB、内存 ≥3.25 GiB；worker 配置为 ≥26 GiB / ≥5 GiB；5 分钟负载 >4 拒绝新启动。检查不预留资源、不代替用户协调并发；root/Docker 状态目录在不同分区时还需人工检查 Docker 分区。`stop` 保留所有数据；任务退役仍走下文归档和实际恢复入口。

## 隔离项目退役

仅适用于已结束、登记为 `acceptance` 的独立项目。先预览清单，再核对 task、project、标签及删除授权。`--apply` 会在归档和实际恢复验证通过后删除项目的数据库卷。任何一项不符便保留现场。

```bash
mw-docker retire --task mw-issue42 --project mw-issue42
mw-docker retire --task mw-issue42 --project mw-issue42 --apply
```

只支持由本工具登记、镜像归属匹配的acceptance项目，以及单个本项目拥有的PG14数据volume。数据库支持固定的 `postgres:14.24-bookworm@sha256:…`，也兼容旧 `postgres:14-bookworm` / `postgres:14` 引用及其 `docker.io/library/` 别名，但必须核对容器实际镜像 ID，以及已审查的官方 RepoDigest `postgres@sha256:993166bee3ea12e2baa70f47efe7ba4a191b3e92f44f9767eaefbb6194f53872`；仅有 tag 或来自其他仓库的同名 digest 不足以通过。Compose service 可叫 `pg`，不依赖必须命名 `postgres`。TLS service 使用共享的 `nginx:1.28-alpine` 时，也必须核对固定官方 manifest digest 和容器实际镜像 ID。PG/TLS 共享基础镜像不得带 `io.market-watch.*` 任务或发布归属标签；仅移除本项目容器，共享基础镜像保留。基础镜像更新后，未知 digest 会拒绝退役，需审查并更新允许的 digest 后重试。应用镜像仍要求 managed、task、project、acceptance 用途全部匹配；所有镜像检查读取容器实际 ID，不信任可变 tag。归档私有inspect、配置和bind材料，停止应用写入，导出所有非template库及全局角色；在该Ubuntu PG上新建临时库实际恢复，核对所有public表行数和来源稳定性。恢复检查覆盖所有非系统schema的表行数及排序后JSON内容SHA256，来源库也再次核对，避免同数异内容或独立故障schema漏验。成功后重新核对容器、卷、网络和其他引用，删除明确资源，再登记task完成和删除无引用任务镜像。

共享卷、外部卷、非PG卷、bind数据库和外部数据库需要单独审查，不自动删除。验证失败保留卷；删除容器前失败会尝试重启原先运行的容器。归档位于`~/.local/share/market-watch-docker/archives/`，权限0700；包含角色凭据及env，严禁提交仓库。

项目名含 `production` 时默认拒绝退役，防止误选正式项目。若确认只是命名含该词的隔离验收任务，预览及 apply 都需追加 `--confirm-acceptance-project EXACT_NAME`，其值必须与 task、project 完全一致；登记用途仍须为 acceptance，镜像归属、共享资源和数据库恢复校验全部照常执行。此参数不允许正式／回滚镜像或跨任务生产依赖。

纯构建任务没有容器时：

```bash
mw-docker finish --task mw-issue42
mw-docker cleanup --task mw-issue42          # 默认预览
mw-docker cleanup --task mw-issue42 --apply  # 精确引用，无force
```

用户级Docker wrapper是对日常构建入口的约束，不能阻止使用`/usr/bin/docker`或API绕过。

每天自动清理仅删除：managed=true、开发/验收用途、任务结束、保留期已过、项目无容器、任何运行/停止容器都未引用的镜像。每个ref删除前重新检查；不清理不明归属镜像，不自动删除数据库。可预览：`mw-docker cleanup --automatic`。没有全局prune。

## 定时任务和本地告警

首次安装（Ubuntu amd64，已有上述固定 PG14.24 基础镜像；从Ubuntu包及SHA256固定的官方Moby发布包准备组件）：

```bash
bash deploy/ubuntu/bootstrap-builder.sh
```

安装/重新安装（Buildx已准备，builder镜像已安装）：

```bash
bash deploy/ubuntu/install.sh
```

`MW_BUILDKIT_IMAGE`可为审核过的官方builder镜像；本机Docker Hub连接不可用，本次使用Moby GitHub v0.33.1官方linux-amd64发布包，校验其release SHA256后制作本地 `market-watch-buildkit:0.33.1-official` 镜像。首次安装其他主机时需先安装Buildx并准备该镜像。安装脚本复用已存在的builder；变更GC配置需对专用builder单独停建维护，不会悄悄重建现有builder。

- `market-watch-disk-check.timer`：每15分钟检查可用空间，低于20 GiB时service返回3并写本地journal/终端告警，通知间隔至少6小时。
- `market-watch-disk-daily.timer`：每日04:20（主机时区）记录磁盘、镜像引用、containerd文件层、数据库卷、日志、home/tmp目录大小。
- `market-watch-image-cleanup.timer`：每日04:40清理已结束且过期的任务镜像。
- user Linger开启，因此无登录会话时timer也可运行。没有发送外部邮件、Slack或手机通知。

```bash
systemctl --user list-timers 'market-watch-*'
systemctl --user status market-watch-disk-check.service
journalctl --user -u market-watch-disk-check.service -n 30
mw-docker monitor --detail
cat ~/.local/share/market-watch-docker/alert.json
```

记录：`latest-disk.json`、`disk.jsonl`、`daily.jsonl`、`alert.json`、`last-cleanup.json`。history超过16 MiB保留一个轮换文件，避免监控日志自己无限增长。目录审计用精确只读挂载的临时Ubuntu Docker helper，不暴露主机根目录或改写文件。

启动/停止builder（不删除缓存卷）：

```bash
docker buildx inspect market-watch-ubuntu --bootstrap
docker buildx stop market-watch-ubuntu
```

停用自动任务：

```bash
systemctl --user disable --now market-watch-disk-check.timer \
  market-watch-disk-daily.timer market-watch-image-cleanup.timer
```

保留镜像以及数据观察、性能基线等并行任务；大规模构建/清理会影响CPU/I/O，性能测量必须记录这个环境变化。

固定镜像ID验收：PG服务支持完整`sha256:…`引用，仍必须通过实际镜像ID、官方PG14 RepoDigest及无任务/发布标签检查。跨任务依赖可显式重复提供`--retain-image sha256:完整ID`，仅删除当前project所属容器，保留所列镜像并在完成台账中永久记录自动回收保护；实际引用必须是完整ID，release/rollback/production或不完整归属标签拒绝使用此例外。未列出的应用镜像仍要求本task/project验收归属。先预览再apply，apply前必须仅启动本project PG以便实际恢复验证。
