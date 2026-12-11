# 月度盈亏交付 · 2026-12-11

## 范围和口径

F0：兼容的只读 API、MCP 能力与手机概览卡片，无 schema 或持久格式变更，不更新交易执行 worker。
实现用户认可的预览：概览权益趋势下方的月度热力图、年度抽屉和按账户记忆、默认权益盈亏/切换已实现、等大月格/年度共用色阶、点击月份进入历史并可清除月份筛选。375/412 px 默认三列；150% 字号改两列，避免金额断行。

- 权益盈亏：有效月末权益减有效月初权益，剔除同期非交易资金流水。历史月界允许最多一小时采样偏差并标识估算；当前月保留最近有效估值并显示截止时间，不因周末/断线直接消失。
- 已实现：按平仓时间统计利润、带符号佣金、隔夜利息和已知税费。缺失费用不补零。仅含手工原表 PL 的数据标明来源口径。
- 已核实券商时区的账户按 UTC 归月；未知时区的已实现暂按原券商日期归月，权益口径不可用。详情说明明确区别。
- API 金额统一输出十位定点小数，避免导入表格长小数被前端漏算。
- 缺月界估值、资金依据或费用的数据不作零；留存记录范围之外的月份不补造零值；年度金额标为“已知月份合计”。
- 权益月份定位当月持有或平仓的相关订单；已实现只定位当月平仓。历史列表明确提示整笔已实现盈亏不等于当月贡献。尚无可靠的每笔历史月界估值，因此本轮不捏造逐单当月贡献。
- 不重新启动历史行情回补任务；可使用已有权益重算数据。只有成交簿、没有权益月界估值的归档账户，使用已实现口径。

新增读取：
- GET `/api/trading/equity/monthly?account_id=…&year=…`
- GET `/api/trading/equity/monthly/orders?account_id=…&year=…&month=…&mode=equity|realized`
- MCP `trading_monthly_pnl` / `trading_monthly_orders`，复用 account grant 和 trading:read 授权；客户端 `scripts/trading_mcp.py` 已支持。

## 验证

- 完整 Web 构建通过：`/tmp/mw-monthly-web-build-final.log`。
- API 构建通过：`/tmp/mw-monthly-api-build-final.log`。
- 36 项后端测试：monthly、archive、equity risk、MCP；`/tmp/mw-monthly-backend-acceptance.log`。
- 覆盖跨月浮盈增加与次月回吐、入金剔除、手续费、月界现金边界、断线保留最近估值、时区换月、DST 歧义、缺数据、来源 PL、跨账户隔离，以及 HTTP/MCP 授权。
- 手机专项：`MOBILE_MONTHLY_ONLY=1` 运行 `web/tests/mobile-trading.browser.cjs`；`/tmp/mw-monthly-browser-final.log`。覆盖两种口径、年度持久化、月份定位与清除、重试旧值保留、归档口径、375/412 × light/dark × 14/21 px 根字号。
- 完整交易页回归通过：`/tmp/mw-monthly-full-browser.log`。
- 实际开发部署后的真实认证/真实 API，无 mock、只读：`/tmp/mw-monthly-deployed.cjs`、`/tmp/mw-monthly-deployed.log`。demo/live/archived 总额与 API 一致、两种口径和月份跳转正常；实盘有 12 个权益月份，抽查归档有 3 个已实现月份，模拟缺有效月界估值。无交易写入及页面异常。
- nginx 配置、API `/readyz`、新模块 Ruff 与 git diff --check 通过。
- 截图人工查看后，增强口径选中态，并调整大字号为两列；最终截图在本目录。真实账户截图仅在 `/tmp/mw-monthly-real-evidence`，不提交或发布。
- 未进行 Android 真机验收；Chromium 忽略本地 TLS 证书错误不等于完成 Android 信任链验证。

## 开发部署与回退

主机：Ubuntu 本机 Docker `mw-dev`。
地址：https://192.168.7.232:18443/m/trading
仅更新 Web 和 API；原有资源兼容挂载、APK 下载、数据库、供源和通知配置保留。

当前镜像：
- Web `sha256:eba186bfdf50e1da12efb273dcac7469e89f0ce752e64f6586b44545ba112914`
- API `sha256:82ac5697e2445b370d9464817a1924983d62d26cd44e908fdb948edb46f09966`

回退镜像：
- Web `sha256:a18f77d1baf365969edd444c061fdebfc9be7e499b4f2d45587b15b851ce17ca`
- API `sha256:d8680363853a4b76b2726198ee0ccb01f4c1fd6a169bb53fe6211ca61db1dbb1`

持久配置：`/home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`
本轮备份：同目录 `run.before-monthly-pnl-20261211.json`。只恢复对应服务 image，不能整份覆盖其他任务后续配置。

启动：
```sh
docker compose -p mw-dev -f /home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-deps --no-build api web
```
停止：使用同样的 project/config 参数执行 `stop api web`，不能 down 共享实例。
交易 worker ID 与启动时间保持不变：`ae23d5c28533a260511268b933a3851e6163c30145c39bc02ef6f50bb54764df` / `2026-12-10T05:11:28.790176142Z`。

未 PR、CI、合并、tag 或发布生产。保留工作树中此前未提交修改。

## 后续视觉打磨（同日）

用户认可按 GitHub Contributions 的固定月份布局与交易日历的信息层级打磨现有热力图。实现保持无第三方热力图依赖：年度内正负盈亏分别按绝对金额排名映射五级 diverging 色阶，避免极端值压平其余月份；0 中性、无平仓、缺数据/待核对和未来月份使用不同状态，缺失采用虚线边界，本月使用标签与蓝色描边。图例标明颜色由浅到深表示金额由小到大。金额、符号与 screen-reader 标签仍独立表达，颜色不是唯一线索。

- 手机专项再通过：`/tmp/mw-monthly-polish-focused.log`，包括年度色阶断言、缺失状态、账户/口径联动、375/412 浅深主题和大字号。
- 完整交易回归：`/tmp/mw-monthly-polish-full.log`，`mobile trading browser acceptance passed: /evidence`。
- 打磨后截图人工查看：`monthly-polish-light.png`、`monthly-polish-dark-large.png`。
- 仅 Web 更新至开发实例：`sha256:6a86f6451bc5b9ce02a3150801cfd0ccea9766f6fe2081ed03593405b9c24005`；API 保持 `sha256:82ac5697e2445b370d9464817a1924983d62d26cd44e908fdb948edb46f09966`。
- Web 本次回退镜像为 `sha256:eba186bfdf50e1da12efb273dcac7469e89f0ce752e64f6586b44545ba112914`。仅回退 `web` image；对应配置快照 `run.before-monthly-pnl-polish-20261211.json`。交易 worker 和 API 未改。
- `/readyz`、Nginx 配置和 `git diff --check` 通过。未进行 Android 真机验收。

## 双色纯净月历（同日，用户认可）

取消所有月份格灰框、当月蓝框与“本月”标签；当月改为跟随本格文字色的小圆点。盈亏红绿各三级（年度绝对金额排名），0 中性。缺失/未来月份透明底并显示 —，不等于零；不再显示逐格灰色“估算”，估算月份和日期规则集中在计算说明抽屉，无障碍月份标签保留估算语义。

完整 Web 构建 `/tmp/mw-monthly-pure-build-final.log`、月度专项 `/tmp/mw-monthly-pure-focused.log` 通过，新增 computed-style 断言确认月份没有持续描边，验证估算月份可在抽屉查询，覆盖 375/412、深浅主题、100/150% 字号和月份联动。最终截图人工查看，无框样式生效；见 `monthly-pure-light.png`、`monthly-pure-dark-large.png`。

开发实例仅更新 Web：`sha256:633d98ed0e336ded10e4d97e5a6f5e7aa502fee030307f0a55a4bc7a9b355261`。回退 Web 为 `sha256:6a86f6451bc5b9ce02a3150801cfd0ccea9766f6fe2081ed03593405b9c24005`；配置备份 `run.before-monthly-pure-20261211.json`。真实开发认证只读复核日志 `/tmp/mw-monthly-pure-deployed.log`。API、worker、数据库均未更改。未做 Android 真机验收。
