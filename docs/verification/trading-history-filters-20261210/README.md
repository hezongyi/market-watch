# 历史筛选及成交图表验收

## 范围

本次增量为 F0：兼容的只读 API 查询与手机 UI 调整，无新增 schema 变更。工作树 `market-watch-account-archive`，分支 `feat/trading-account-archive`，基线 `f9fd35c3`，候选包含未提交改动。此前订单归档实现另见原方案，不能将其迁移归为本次 F0。

- 删除权益趋势「查看这段交易」。历史页右上以共享 ListFilter 替换加号。
- 抽屉筛选已平仓、历史挂单、资金流水，以及日期和品种；自定义结束日期包含当天。关闭不应用，应用后由服务端筛选。
- 删除分类按钮与「更早记录」，使用真实滚动容器触发游标续页；失败允许重试；离开及打开抽屉暂停加载。图表返回保留筛选与列表位置。
- 修正历史成交行情映射：优先唯一、当前工作区的有效自建行情；不再指向已停用的旧 feed。多候选和时区未知明确提示。
- 修正图表冷启动原生竖线索引错位，切换周期保留完整持仓范围，出场匹配实际 K 线区间；减少重复文字与引导线干扰。

## 已完成验证

- 完整前端构建（含许可原生图表）通过。
- 后端 `test_trading_archive.py`：7 passed。
- `mobile-trade-location.cjs` 与 `mobile-alert-event.cjs` 通过。
- `mobile-trading.browser.cjs` 完整通过：375/412px、深浅主题、14/21px 字号、服务端筛选参数、84 条分页、连续 503 后手动重试、图表与返回等。
- `MOBILE_EVENT_LOCATION_ONLY=1` 告警图表专项通过，无 pageerror；未宣称旧的整套更多页脚本通过。
- 已部署页面真实认证、真实实盘历史查询、成交 K 线及五个原生标记、返回历史、筛选资金流水通过；无业务 API mock，无下单。
- readiness ready；nginx -t 通过；旧/新版本化 chart JS、manifest 均 HTTP 200 且类型正确。旧 shell entry 和资产只读挂载保留，避免仍缓存旧入口的客户端请求失效。

证据在 Ubuntu 本机 `/tmp/mw-history-browser-evidence`、`/tmp/mw-history-alert-regression` 和 `/tmp/mw-history-real-evidence`。真实账户截图为私有资料，不入库。日志 `/tmp/mw-history-browser.log`、`/tmp/mw-history-backend-tests.log`、`/tmp/mw-history-deployed.log`。

## 运行及回退

Ubuntu 本机 Docker 项目 `mw-dev`，地址 https://192.168.7.232:18443/m/trading 。

- Web：`market-watch-web:history-filter-delivery3-20261211`，`sha256:8de81f64db68964f21735cc2c8291056beef1fddbddac622054f95d545e69c1b`。
- API：`market-watch-api:history-chart-20261211`，`sha256:6fa189bee70fbff296f5b068b449bcf8a6ba010b6321ab1a0a8a79202d573afe`。
- worker 与其它服务未更新。未发布生产、合并或打 tag。

私有 Compose 路径：`/home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。启动/定向更新：`docker compose -p mw-dev -f <该路径> up -d --no-deps --no-build web api`。停止这两项：`docker compose -p mw-dev -f <该路径> stop web api`，勿对共享开发实例执行 down。

同目录保存 `run.archive-before-history-filter-api-20261211.json`、`run.archive-before-history-filter-web-20261211.json` 与 `run.archive-before-history-asset-compat-20261211.json`。回退前核对运行镜像，只恢复目标角色的 image 后定向 up，不整体覆盖其它服务配置。旧 Web image 为 `sha256:41f266893b65550eb79ec5d5173ce3be8fda102521924292c15645d358682164`，旧 API image 为 `sha256:32502c0d2a96fe7761f82a55ce95c458152ca7aed5e1a87197daf4cfa28f7a7e`。

## 明确限制

- Chromium 手机视口与部署网页已验；Android 真机、真实旧 SW 升级路径尚未单独验收。
- 八个旧归档账户的原始订单时区尚未确认，仍保留「券商时区待核实」提示，不猜测精确图表坐标。当前已核实实盘账户的定位已实测通过。

## 后续：历史品种下拉选择（2026-12-10）

用户反馈不知道历史有哪些品种，输入代码需要反复试探。已改用现有 DataSelect/MobileSelect，下拉只列当前账户完整历史实际出现的交易品种，去重排序，保留「全部品种」；不从已加载分页推断。此版尚未联动类型和日期，已由下述后续版本替代。资金流水不显示品种字段；加载失败可重试，关闭取消请求。只读 `/api/trading/archive/symbols` 沿用账户授权，不包含当前持仓和资金流水，无 schema 变化（F0）。

- `mobile-trading.browser.cjs` 在新候选产物完整通过：下拉实际选项、未出现品种排除、选中后的服务端参数、八组视口/主题/字号及现有交易页回归。证据 `/tmp/mw-history-symbols-browser-evidence`，日志 `/tmp/mw-history-symbols-browser.log`。
- 新候选完整构建通过；候选镜像内后端档案测试 8 passed，包括账户隔离、去重、已平仓及历史挂单覆盖、排除现金及当前持仓。
- 已部署真实网页分别核验 live、archived、demo，选项与 API 完全一致（此次分别为15、5、3个），选中品种后查询正确，无 pageerror。
- 真实账户下拉截图仅保存在私有 `/tmp/mw-history-real-evidence/symbols-*.png`，不提交；部署浏览器日志 `/tmp/mw-history-symbols-deployed.log`。
- Web 更新为 `market-watch-web:history-symbols-20261210` / `sha256:1cf1f7a85f853abb7f148f17de8e32318b60ef620e6fdd9556e93eae83ae4094`。
- API 更新为 `market-watch-api:history-symbols-20261210` / `sha256:85b309cd8d65821c01eef894dbc35d7c0baa4dc5902984c0fa7708a16e657c74`。
- 其它服务未变，旧入口及指纹资产继续保留。私有同目录 `run.archive-before-history-symbols-20261210.json` 保存本次更新前配置；回退仅恢复目标服务 image，再定向 up。访问地址和启动/停止方式同上。Android 真机仍未单独验收。

## 后续：品种随记录类型和日期联动

按用户新反馈调整：品种选项取当前账户、当前记录类型和日期范围内实际匹配的记录，全量查询、不受已加载页和游标限制。服务端提取共享 query_scope，品种查询忽略当前 symbol 和 cursor，订单列表复用相同日期/类型谓词。日期结束仍为 API exclusive，手机包含用户选择的结束当天。

更改上游条件时取消旧请求；新结果不含已选品种时自动回到「全部品种」，否则保留选择。日期未填完整或品种尚未读取完时不能提交旧品种；空范围显示轻量提示。资金流水继续隐藏品种。

- 风险 F0：兼容只读 API 与局部 UI，无迁移、无交易写操作。
- 后端档案测试 8 passed，覆盖类型、日期边界、空范围、账号隔离、忽略当前品种与分页，以及品种与订单查询结果一致。
- 完整 Web/API 候选构建通过，候选内档案测试再次 8 passed。
- 新候选 `mobile-trading.browser.cjs` 完整通过，包括类型/年度联动、失效品种清除、空范围仅保留全部品种、取消不修改已应用条件，以及375/412px深浅主题/字号和现有交易页回归。证据 `/tmp/mw-history-scope-browser-evidence`，日志 `/tmp/mw-history-scope-browser.log`。
- 已部署真实网页在 live、archived、demo 三类账户分别验证：默认品种正确、指定无记录年度时自动清除已选项、历史挂单品种与对应 API 一致、资金流水隐藏品种；无 pageerror。日志 `/tmp/mw-history-scope-deployed.log`。
- Web：`market-watch-web:history-symbol-scope-20261210` / `sha256:4993270d43ec8f93f2b764fbf54c673ba9942fa47c509660a99ffbe173087e4b`。
- API：`market-watch-api:history-symbol-scope-20261210` / `sha256:d8680363853a4b76b2726198ee0ccb01f4c1fd6a169bb53fe6211ca61db1dbb1`。
- 仍为 Ubuntu Docker `mw-dev` / HTTPS 18443，启动/停止命令同上。其它服务未更新；私有回退副本 `run.archive-before-history-symbol-scope-20261210.json`，仅恢复目标角色 image 后定向 up。旧静态资产保留；readiness ready，nginx -t 通过；未发布生产。
- 本段更新优先于上段旧版的品种范围描述，Android 真机未单独验收。
