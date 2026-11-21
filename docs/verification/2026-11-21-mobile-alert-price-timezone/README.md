# 手机告警参考价、价格排版与显示时区

2026-11-21；F1（独立持久偏好和通知呈现，沿用 Preference，无 schema 迁移）。

最终本地构建 shell：`ef0dc88a7945242f`。

代码基线 `73c9d3eb61a3d307ff13704cabaa7247a91ed77f`；实施分支 `feat/mobile-alert-price-timezone-20261121`。目前完成源码、构建、隔离夹具行为与截图验收。**尚未部署开发实例，不能作为真实 Android 或真实供源持续健康的证明。**

## 实现

- 固定价格/区间规则显示同身份行情的参考价和价格差，价格精度及尾零沿用行情定义；复用自选分段数字样式。指标、动态线及 ATR 不做错误的价格相减。
- 可见的执行中规则共享手机行情连接、去重订阅。来源不匹配、断线、过期/降级或休市时隐藏实时距离，保留末次价格及明确时间。报价不是后台规则健康状态。
- 更多新增显示时区，默认 Asia/Shanghai；复用 Preference 独立 `mobile_display` 键和 profile 缓存。认证和 CSRF 沿用已有边界。
- 手机图表与更多双向同步时区，原位更新 widget。页面/记录/日志/简报/触发定位统一时间显示；交易覆盖日期标 UTC，维护和静默时段保留其独立设置。
- 到期输入按选中时区解析，DST 缺失时间拒绝，重复时间须选择偏移；不平移 UTC 数据或修改旧截止时间。
- 新告警通知仅在投递边界替换系统生成时间行；原始证据、自定义内容、ack、深链、重试、规则计算和桌面偏好保持原语义。

## 检查与证据

在本工作树执行：

```bash
cd web
npm run build
node tests/mobile-alert-price-timezone.cjs
node tests/chart-time.cjs
node tests/chart-price-format.cjs
node tests/mobile-alert-view.cjs
node tests/mobile-alerts.cjs
MOBILE_ALERT_OUTPUT=/tmp/mw-alert-price-timezone-final node tests/mobile-alert-price-timezone.browser.cjs
MOBILE_ALERT_OUTPUT=/tmp/mw-alert-price-timezone-regression node tests/mobile-alerts.browser.cjs
MOBILE_CHART_TIMEZONE_ONLY=1 MOBILE_CHART_OUTPUT=/tmp/mw-alert-price-timezone-native node tests/mobile-chart.browser.cjs
MOBILE_CHART_ISOLATION_ONLY=1 MOBILE_CHART_OUTPUT=/tmp/mw-alert-price-timezone-isolation-final node tests/mobile-chart.browser.cjs
```

均通过。告警专项涵盖精度/距离、来源隔离、订阅去重、规则条件切换后订阅释放/恢复、实时降级、REST 蜡烛 readiness、保存失败、断网重连期间保存、UTC 截止不变和 DST 输入。原告警20项生命周期/表单/记录回归通过。使用实际许可 widget 验证默认时区、双向同步、指标参数保留、失败回退和重载恢复；桌面增强指标窗口、原生保存与布局隔离通过。

375/412px、深浅主题、100%/150% 字号截图见本目录；这些是浏览器夹具，未代替 Android WebView 真机。

```bash
PYTHONPATH=backend /home/quant/repos/market-watch/.venv/bin/python -m pytest \
  backend/tests/test_mobile_display.py \
  backend/tests/test_chart_alert_notifications.py \
  backend/tests/test_notification_transport.py -q
/home/quant/repos/market-watch/.venv/bin/ruff check \
  backend/alerts/mobile_display.py backend/alerts/api.py backend/alerts/notify.py \
  backend/tests/test_mobile_display.py backend/tests/test_chart_alert_notifications.py
```

后端23 passed、1 skipped；跳过的是既有显式 PostgreSQL 专项，不是新增偏好测试。新偏好默认/保存/其他偏好隔离、IANA 校验、HTTP 认证与 CSRF、跨日和冬夏偏移通过。MockTransport 实际出站载荷验证 UTC+8，存储证据仍为 UTC，重试不增加触发次数；未发送真实 ntfy。

独立 Spec 与 Standards review 发现并修复：蜡烛采样 readiness、较老确认价携带的新降级状态被丢弃、保存途中网络变化卡住，以及规则条件变更不更新订阅。修复后两个 reviewer 均只读复核通过。

## 开发部署状态与下一步

实际主机为 Ubuntu Docker，持久项目 `mw-dev`，用户地址 https://quant.kookvv.com:8443 。本次未改任何真实规则、次数、告警记录、供源和通知配置。

部署前已记录容器/挂载及持久启动配置的私有快照：`~/.local/share/market-watch-dev/evidence/alert-price-timezone-20261121/`（包含私有信息，不提交）。已核实当前实际镜像：

- API / notification-worker / market-runtime：`sha256:58287792e73ce88d0f691957f188eb6bc2d9b73c2d0ad8d55a7b3942b992290d`。
- web：`sha256:75b21a67a980bea3196b3aec13151919bb215ae1686a937f1e60f588efec8fc4`。
- data-worker：`sha256:e1b48c618fa5437d83bb9b2b975407c7da4494b9ddaf02c8bfa865ac90c169cc`，保留。

本机根文件系统142G，仅约400MB可用，未冒险启动 Docker 构建或替换容器。已请求允许清理可重建下载/包管理缓存，尚待回复；不可清理数据库、镜像、分支或工作树来绕过这个节点。

后续：重新核实实例未被其他任务推进；腾足构建空间后用 `mw-docker build` 构建有归属的 web/API 候选，只定向更新 `web api notification-worker`，保留 market-runtime、data-worker、PG、TLS、ntfy 与下载挂载，核对并同步持久 run.json。通过同域名实际认证只读检查与浏览器截图后更新本文状态和镜像。

启动/停止沿用 `mw-dev up` / `mw-dev stop`（待部署本任务时依然只用 Compose `up -d --no-build --no-deps` 更新所需服务）。回退仅恢复本次三个服务的旧镜像引用，并同样定向重建；不整体覆盖其他任务配置，不恢复/改写数据库。

尚需：开发实例部署后只读 smoke；用户 Android 真机查看布局、时区和原生图表。未合并、未打 tag、未发布 Unraid。此前“触发定位来源不一致”未复现，不将其声称为本次已修复。
