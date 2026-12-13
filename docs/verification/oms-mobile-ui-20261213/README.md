# OMS 手机 UI 开发实例验收

部署时间为 2026-12-13 04:30 UTC。部署目标是 Ubuntu quant-server 上的持久 Docker 项目 `mw-dev`。源码为 `764cb7118f916f28189a623395e63fa6b48d4793`，Web 镜像为 `market-watch-web:oms-mobile-764cb711-20261213`，镜像 ID 为 `sha256:d70d6b1409bfa57e67774af83892fba4f25b0b6d8acbfddf985c6af947682771`。镜像构建标记显示 `dirty=false`。

## 部署范围

只替换 Web 服务。部署使用的持久 Compose 配置位于用户私有状态目录中的 `updates/mw-mobile-resume-20261117/run.json`。该配置已备份到同目录的 `run.json.pre-oms-mobile-20261213`，权限为仅当前用户可读写。本轮只改了 `services.web.image`。

新 Web 容器 ID 为 `f15aedc262896cf4ad26b60c5f7815b4dbec713b681394076c11bce68c2a91e9`，运行状态正常，原有 68 个挂载全部保留。数据库、API、交易 worker、行情 worker、数据 worker、通知 worker、TLS 和 ntfy 容器均未重建。部署前 Web 镜像为 `market-watch-web:watch-motion-20261213`。3 个与持久挂载重合的静态资源在构建产物和挂载源之间 SHA-256 一致。

首次从有并行未提交改动的工作树构建时，TypeScript 因 `MorePage` 与 `BriefingsSheet` 参数暂未同步而失败。没有改动该并行工作。随后从干净提交 `764cb711` 建立独立工作树构建成功，保留许可图表文件用于构建。其间开发实例未受影响。

## 验收结果

- 公开开发入口 `https://quant.kookvv.com:8443/m/` 使用正常证书返回 HTTP 200，缓存策略为 `no-store`。
- `/m/trading` 返回 HTTP 200。入口 JavaScript、既有 provider subscriptions 资源和 CSS 均返回 HTTP 200。
- `/m/shell-manifest.json` 返回 HTTP 200，版本为 `0e99b4cc806bc73b`，清单中 6 项资源全部可读取。
- 只读认证 API 返回 `ready`。账户摘要包含 1 个模拟账户、1 个实盘账户和 8 个归档账户。只读取模拟账户的交易状态，返回 20 条计划记录、1 个订单，快照完整。没有创建计划、提交订单、发送通知或刷新数据目录。
- 容器内 Nginx 配置检查通过。
- 先前源码级浏览器回归覆盖 320、375、412px，浅色和深色主题，以及 14px 与 21px 字号。模拟计划状态、未知回执和回撤捕捉专项通过。该回归使用合成夹具。
- 本轮未做 Android 真机验收、MT4 终端联验或真实券商操作。

## 访问和回退

开发入口为 `https://quant.kookvv.com:8443/m/`。手机交易工作台可从 `/m/trading` 进入。启停及状态查询沿用 `mw-dev up`、`mw-dev stop` 和 `mw-dev status`。

如需回退，只将上述私有 `run.json` 中 `services.web.image` 恢复为 `market-watch-web:watch-motion-20261213`，再使用该配置执行 `docker compose -p mw-dev -f <私有 run.json 路径> up -d --no-build --no-deps --force-recreate web`。不要用旧配置覆盖其他服务的当前配置。

## 已知限制

Ubuntu 本机直连端口 `192.168.7.232:18443` 当前 TLS 证书于 2026-12-11 到期，使用有效的 TLS 验证访问会失败。面向开发用户的公开入口 `quant.kookvv.com:8443` 本轮已验证正常。TLS 证书未在本次 Web UI 部署中更新。

## 更多页改版与工具退役

2026-12-13 05:32 UTC 在同一 `mw-dev` 实例部署更多页改版与市场简报退役。镜像由工作树 `market-watch-v22` 构建，源码基线为 `764cb711`，包含本次未提交改动。API 镜像为 `market-watch-api:dev-more-retirement-20261213`（`sha256:84cfc0281d7472d4dbc254f6871fcdecf2358375e90e68d80de9c40623ca96c7`），Web 镜像为 `market-watch-web:dev-more-retirement-20261213`（`sha256:8cf99ca0aa61eb9169b6f99e1048c3dd85a0bc9febc46e067af4f826861f27d9`）。

方案逐项核对如下：

- 更多页按“行情与数据、通知与记录、偏好、应用”组织；运行日志留在通知与记录组，数据管理和行情连接归入行情与数据组。
- 市场简报和独立头寸计算器入口已移除。新建简报计划与预览 API 返回 410，通知 worker 不再生成、领取或发送晨报。
- 已发送通知中的历史报告链接仍可打开只读报告，历史报告表和历史数据均保留。
- 迁移 `bk64_retire_market_briefings` 已在开发数据库执行。每日简报计划已停用，未投递简报已取消；迁移后查询确认启用计划、待投递简报和待发送 Outbox 均为 0。
- 头寸计算组件与独立合约数据已删除。订单盈亏仍使用的精确小数运算迁入 `decimalMath.ts`，交易浏览器回归和小数边界检查通过。

部署时只替换 API、通知 worker 和 Web 镜像。交易 worker、行情 worker、数据 worker、PostgreSQL、TLS、ntfy 及持久静态资源挂载均保留。部署后 API `/readyz` 返回 200，API、通知 worker 和 Web 容器运行正常；手机端页面壳返回 200。

浏览器验收通过“更多”页 375/412px、浅色/深色、14/21px 字号及抽屉流程；历史报告链接、交易页和手机小数运算回归通过。后端简报及通知测试 19 项通过，隔离 PostgreSQL 迁移测试通过。完整告警图表浏览器用例仍在图表时间锚点断言失败，未覆盖到它后面的导航步骤。

该部署使用的 Android 手机 TLS 证书已于 2026-12-11 到期，因此手机 WebView 的证书信任链仍待续签处理。

### 快捷入口与设置层级改版

后续根据页面复核，将更多页进一步调整为清晰的功能首页：标题下说明页面用途；数据管理与告警记录成为两张快捷卡片；行情连接和后台通知以状态胶囊呈现，运行日志归入“运行服务”；主题与时区归入“偏好设置”；应用更新和版本信息保留在“应用”组。原来的简报和独立头寸入口仍已退役。

重新构建通过。“更多”页浏览器回归在 375/412px、浅色/深色、14/21px 字号下通过，并覆盖快捷卡片无溢出、触控尺寸、设置抽屉、返回及日志流程。截图保存在 `/tmp/mw-mobile-more/more-light-375-14.png` 与 `/tmp/mw-mobile-more/more-dark-412-21.png`。

窄屏再打磨增加了 320px 视口：状态行在极窄宽度下将当前值放到主标签下方，避免状态胶囊挤压功能名称。完整浏览器回归通过 320/375/412px、浅色/深色、14/21px 字号矩阵；320px 大字截图保存在 `/tmp/mw-mobile-more/more-dark-320-21.png`。

2026-12-13 06:33 UTC 将快捷入口改版部署到 `mw-dev`。Web 镜像 `market-watch-web:dev-more-redesign-20261213` 使用源码提交 `9b9eb0159dad39fefb456368bf0aa2e8aba17b77`，镜像 ID 为 `sha256:2e19a131f13d0eec55499760e8bd1010f9a1490ddc43b84352c4716f30d9169f`。新 `/m/` 页面壳及 JavaScript 均从运行中的 Web 容器成功读取，资源包含“快捷入口”“运行服务”“偏好设置”等新文案。API、交易 worker、通知 worker、行情 worker、数据 worker、TLS、ntfy、数据库及 Web 的 68 个持久资源挂载均保留。手机直连 TLS 证书到期问题仍存在。

2026-12-13 07:30 UTC 部署 320px 窄屏打磨，Web 镜像 `market-watch-web:dev-more-polish-20261213` 使用提交 `8eafdee65256366717512fd613f59564c1486b70`，镜像 ID 为 `sha256:553a5dd3404b425c3f7b788161450d4e2589fd078805dbce81944f3d95b0136b`。更多页自动回归覆盖 320/375/412px、浅色/深色及 14/21px 字号，全部通过。部署后 Web 容器提供新 JS/CSS，API readiness 返回 200；API、交易 worker 和通知 worker容器未被重建。旧 68 个静态资源挂载继续保留，三个与当前构建重合的挂载文件哈希一致。

随后按使用路径去掉“更多”页单独的“告警记录”快捷入口，因为告警页已有“记录”标签。保留行情数据下方的数据管理横向入口，以及后台通知里的完整“通知与事件记录”（包含异常/恢复与系统事件）。浏览器回归检查更多页不再出现“告警记录”入口，并从后台通知进入事件记录；320/375/412px、浅色/深色和 14/21px 字号全部通过。构建截图位于本机 `/tmp/mw-mobile-more/`。

2026-12-13 07:54 UTC 已将这项调整部署到 `mw-dev`。Web 镜像 `market-watch-web:dev-more-record-dedupe-20261213`，镜像 ID `sha256:9ffc6ff6fe3c7cebdd8dcd549565beb7b7a3b812f31e24bd9b9309116a58578d`，源码提交 `396a2feabccff46c38ebe12123026ef1f37ce57c`。部署只重建 Web，68 个挂载保留；API、所有 worker、数据库、TLS 与通知容器未重建。`/m/`、入口 JS/CSS、shell manifest 和 `/readyz` 均返回 200，Nginx 配置检查通过。回退 Web 镜像为 `market-watch-web:dev-more-polish-20261213`；持久 Compose 配置只需将 `services.web.image` 恢复到该镜像并定向重建 `web`。
