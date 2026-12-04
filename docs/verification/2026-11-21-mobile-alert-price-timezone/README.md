# 手机告警参考价、价格排版与显示时区

2026-11-21；F1（独立持久偏好和通知呈现，沿用 Preference，无 schema 迁移）。

最终本地构建 shell：`ef0dc88a7945242f`。

代码基线 `73c9d3eb61a3d307ff13704cabaa7247a91ed77f`；实施分支 `feat/mobile-alert-price-timezone-20261121`。已完成源码、构建、夹具行为/截图及开发实例真实页面验收，并部署到 Ubuntu Docker `mw-dev`。**浏览器验收不代替 Android 真机，也不证明旧的上游供源问题已经恢复。**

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

## 开发实例部署与验收

2026-11-21 已部署；实际主机 Ubuntu 本机 Docker，项目 `mw-dev`，用户地址 https://quant.kookvv.com:8443 。构建提交 `69698562`，shell `ef0dc88a7945242f`。此后文档提交不改变所部署代码。

前次因磁盘约400MB不足暂停；本轮重新核实余量7.7GB后构建，不另行清理用户资源。通过 `mw-docker build --task mobile-alert-price-timezone-20261121 --project mw-dev --purpose development` 分别构建 API/Web（Web 显式仓库根 context），只定向重建以下三个服务：

| 服务 | 当前固定镜像 ID |
|---|---|
| api / notification-worker | `sha256:781f21d1d3046643509916eea99b8e1c39ce9be7ed52e09140ed3763275f10f0` |
| web | `sha256:461262e3306e424e2a19f9f879e330bf758351ae8fccffda272488cc2cf41ad3` |

- 运行配置同步至持久入口 `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。实际镜像与启动配置一致，API包245个源文件逐一匹配本工作树。
- market-runtime、data-worker、PG、TLS、ntfy 容器 ID/启动时间不变；全部挂载和环境变量映射保持一致。未重置数据库或迁移 schema。
- 11 条规则的 ID、配置、生命周期、版本、运行次数、触发次数和到期瞬间不变；16 个不可变版本及237项静态偏好保持不变。worker健康、运行状态及订阅读取产生的状态游标可自然推进。
- HTTPS证书正常校验。域名 `/readyz`、手机页面、认证 session、时区、告警、health、chart manifest 均200；未认证时区接口401。
- 实际新 Service Worker 字节与本地验证构建相同。APK更新清单未改变，下载文件SHA-256匹配；没有新增原生APK改动。
- 真正登录已部署页面，设备时区设纽约：更多默认UTC+8、时区抽屉选中北京时间；真实许可widget使用原规则完整品种ID及 Asia/Shanghai，并实际出图；切页保留同一widget。告警与数据页正常出画面，浏览器pageerror为0。
- 实际活动规则 XAUUSD 在部署前后都是 `health=stale / execution=recovering`，检查时间继续推进；API报价为较早已确认M1收盘、`fetch_status=unavailable / quote_ready=false`。UI正确显示末次价及UTC+8采样时间，隐藏实时距离。本轮未修复或宣称其供源恢复。
- 日志另可见 Yahoo metadata 上游 SSL 网络失败，相关代码未变。本轮没有把单个上游请求500误记成时区/告警页面验收失败，也不宣称全部供源健康。
- 已在实际通知worker内只读核验读取Asia/Shanghai偏好并将UTC跨日时间格式化为UTC+8；未调用投递。
- 实际实例验收无规则/偏好/ack/通知写入；未发送真实ntfy。写流程、保存失败、DST与通知载荷继续以本目录明确夹具验证为证。

脱敏结果见 [deployment-summary.json](deployment-summary.json)。真实页面截图、请求证据、前后完整配置存于私有目录 `~/.local/share/market-watch-dev/evidence/alert-price-timezone-20261121/deployment/`，不提交含真实账户或cookie的资料。

### 运行与回退

当前状态查询 `mw-dev status`。本次定向更新命令：

```bash
docker compose -p mw-dev \
  -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json \
  up -d --no-build --no-deps api notification-worker web
```

停止本次三个服务可用 `mw-dev stop api notification-worker web`（会中断对应功能；本轮未执行）。重新启动/重建沿用上面的定向更新命令，完整实例操作仍为 `mw-dev up` / `mw-dev stop`。

回退旧 API/通知镜像 `sha256:58287792e73ce88d0f691957f188eb6bc2d9b73c2d0ad8d55a7b3942b992290d`，旧Web镜像 `sha256:75b21a67a980bea3196b3aec13151919bb215ae1686a937f1e60f588efec8fc4` 已保留。私有 `deployment/rollback.py` 先确认当前仍是本候选，再只恢复这三个服务的镜像引用与容器，保留其他配置及数据库；本轮未执行回退。

待用户 Android 真机查看布局、时区和原生图表。未合并、未打 tag、未发布 Unraid。此前“触发定位来源不一致”未复现，不将其声称为本次已修复。
