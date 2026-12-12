# 守望 · Market Watch

v2.2 候选的源码与开发实例差异见[验收记录](docs/verification/v22-20261212.md)。交易进程显式选配，账户执行许可单独管理。PostgreSQL 保持 14.24。

个人使用、个人维护的行情与告警工具。支持外汇、黄金、加密资产和股票的原生行情、自建历史与实时接续，提供专业图表、Python 指标、后台告警、通知、手机端及 MCP。

个人 OMS 支持 MT4 账户、计划值守、订单与历史复盘。交易机会由用户判断，批准的计划交给 OMS 执行和保护。账户行情接入与交易许可分别管理。

[当前状态与后续事项](docs/current-status.md) · [操作指南](docs/operating-guide.md) · [版本身份与历史](docs/versioning.md) · [开发约束](AGENTS.md)

## 功能与边界

- Web 以 Advanced Charts 为业务图表入口；手机 `/m/` 与 Android WebView 壳复用网页业务能力。
- 原生行情按供应商能力提供；自建行情维护不可变历史版本，可选择实时接续。不同来源、账户和价格口径保持独立身份。
- HTTP 与 MCP 共用查询和 ChartAlert 用例；告警使用版本、生命周期及幂等事务管理，事件与 Outbox 保持一致。
- [交易 MCP](docs/contracts/trading-mcp.md) 支持按账户查询和保存计划草稿。开发验收使用模拟账户，实盘保持只读。
- ChartAlert 支持价格、区间、画线及已支持指标条件，提供有限触发次数、事件定位、参考价格和时区显示。
- Android 壳当前为 `0.1.6 / versionCode 7`；通知通过 ntfy 投递，点击与确认分别处理，不由网页连接承担锁屏投递。
- 旧 Watch、兼容图表及历史演练的活动入口已退役，历史记录和必要兼容数据保留。旧 Android 精确响停工程也属于历史实现。

## 运行职责

| 服务 | 当前职责 |
|---|---|
| api | HTTP、MCP、认证与查询；不持有持续告警循环 |
| market-runtime | 自建报价与确认、组合聚合、告警指标、ChartAlert 判定及基线激活 |
| data-worker | 原生行情浏览需求、历史网络与计算、图表准备、候选准备和有界保留处理 |
| notification-worker | 简报生成、通知投影、到期投递、通知保留及运行健康提醒 |
| trading-worker（按环境启用） | 运行交易计划管理和 MT4 行情接续，分别核对执行结果和行情进度 |
| web | 同源静态页面与 API/MCP/SSE 转发 |

API 停机时 market-runtime 的判定循环可继续运行，但经 API 传输的 MT4 报价、回执和网页请求会受影响。历史初始化与修复仍需要 data-worker。行情、确认 K 线、规则执行和手机实收应分别验证。

职责入口见 [告警与指标维护](docs/strategy-maintenance.md)。部署模板为 [compose.production.yaml](compose.production.yaml)，实际实例须按有效配置核实。

## 当前开发实例

常规验收复用 **Ubuntu 本机 Docker `mw-dev`**。手机入口为 <https://quant.kookvv.com:8443/m/>。部署前核对实际端口、挂载和数据库连接。PostgreSQL 固定 14.24。

先查状态。整组启停仅在任务需要时使用。

```bash
mw-dev status
mw-dev up
mw-dev stop
```

按[开发实例操作说明](deploy/ubuntu/README.md)核对启动器与实际容器，仅更新受影响的服务。不要用仓库默认 Compose 覆盖私有配置。

生产在独立的 Unraid 实例，操作前按[生产发布手册](deploy/remote-docker.md)核实授权和实际版本。

## 本地开发与验证

需要 Python 3.11+、Node 22+。按 [AGENTS.md](AGENTS.md) 核对基线并使用独立分支，连续开发复用现有工作树。应用开发与验证在 Ubuntu Docker 进行，破坏性测试使用隔离环境。

构建按 [Ubuntu Docker 生命周期](deploy/ubuntu/README.md) 使用 `mw-docker`，明确 task、project 和用途。不要在 Unraid 创建开发或测试实例。

在准备好的 Ubuntu Docker 工具环境中，按改动选择：

```bash
python -m pytest -q
python -m ruff check backend
cd web
npm run build:ui
```

`build:ui` 是公共 CI 的 UI 构建。完整图表构建使用 `npm run build`，需要本机固定版本的许可图表库；许可资源不提交 Git。真实 PostgreSQL 并发、原生图表及 Android 真机验收各有独立证据边界。

Android 当前工程与验收入口见 [mobile/client/README.md](mobile/client/README.md)；本轮手动清单见[当前版本真机验收](docs/acceptance/mobile-current-20261204.md)。

## 版本与发布

- 用 `git rev-parse HEAD` 和 `git tag --points-at HEAD` 核对提交与对应标签，用 `git status --short` 检查本地差异。运行版本以各服务实际镜像及构建信息为准。
- 发布与回退以源码 SHA、固定镜像引用、数据库 revision 和该次清单为依据。
- [版本说明](docs/versioning.md)保留历史版本决策，[更新日志](CHANGELOG.md)记录源码变更；[源码收口证据](docs/verification/dev-closeout-20261203/README.md)说明 v2.0.18 的验收范围。
- 合并、正式 tag 与生产部署按 [AGENTS.md](AGENTS.md) 的授权边界分别执行。

数据库和通知凭据、代理配置、TLS 私钥、许可库及完整浏览器状态均存放在仓库外或忽略目录中。
