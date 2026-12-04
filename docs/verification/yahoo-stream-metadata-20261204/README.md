# Yahoo 订阅元信息修复验证

## 基线与修复

- 基线：main `47967ff78d53aeb33eedb57c8e802b9e1d3ca030`（v2.0.18）。
- F0，无 schema、依赖或价格口径变更；不开展备份/恢复能力核查。
- 注册 Yahoo 订阅时先读取完整本地元信息；本地口径尚未建立才走原有供源验证。
  404/422 保持原错误，供源超时返回 `503 / retryable=true`。
- 正常图表读取和后台元信息刷新不变；注册成功不表示 Yahoo 实时价格可用。

## 自动回归

Ubuntu Docker，已有 API 镜像作为依赖环境；源码只读挂载，网络禁用，
SQLite 内存数据库，不访问持久开发库。回归先于修复：过期目录两例均失败，
失败栈与真实 `resolve → chart_metadata → provider_yahoo.metadata → TimeoutError` 一致。

```sh
python -m ruff check --no-cache backend/alerts/market_stream_api.py backend/tests/test_market_stream_yahoo_metadata.py
python -m pytest -q -p no:cacheprovider backend/tests/test_market_stream*.py backend/tests/test_native_reserve_yahoo.py backend/tests/test_provider_yahoo.py --tb=short
```

结果：Ruff 通过；**124 passed, 80 skipped**。跳过的是需要 PostgreSQL 的用例，
由 PR CI 覆盖；不能把 SQLite 回归写成 PostgreSQL 全套通过。
新增八例覆盖 quotes/bars 的过期目录、首次验证、超时 HTTP、禁用/未知/不可用身份。
已有 mandatory-read 过期刷新用例通过。本人自审、`git diff --check` 通过。

## Ubuntu 持久开发实例 R1

实际运行主机为 Ubuntu Docker，Compose project `mw-dev`，
入口 <https://quant.kookvv.com:8443/m/>；数据库沿用既有远端开发库，
本次无迁移、无新增数据库或 Unraid 测试服务。

2026-12-04 02:21 UTC 只替换 API，启动后 healthy。

- 旧 API：`sha256:f291065d5a9587d348d939322f68e817889447e8efb7c6b69a6814fe8afa9359`。
- 候选 API：`sha256:3d46fd4e143522066e9fec9845547c0afbc1af9c20dc43704916809a934e3c68`。
- 使用 `mw-docker build`，task `yahoo-stream-metadata-20261204`、
  project `mw-yahoo-stream-metadata-20261204`、purpose `acceptance`。
  镜像内 233 个顶层 alerts Python 模块与候选源码一致。
- 实际 launcher 的持久 `run.json` 只变更 `services.api.image`，env/mounts 保留。
  market-runtime、data-worker、notification-worker、web 的容器 ID、镜像及启动时间均保留。
- 切换前后 13 条规则生命周期和 18 个不可变版本的 SELECT 摘要相同。
  通知 transport 配置在切换后两次读取一致；宽泛 notification preference 摘要包含
  持续更新的 worker 心跳，不能用它宣称所有 notification preference 切换前后完全不变。

### 真实页面复测

同一既有 Chromium 容器、412×915、CPU throttle 4、三个新 context，
登录后依次操作数据、告警、更多、自选；每轮 12 条自选。

| 轮次 | 注册数 | HTTP 200 | 注册中位耗时 | 注册最大耗时 | JS 错误 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 21 | 21 | 1412 ms | 3133 ms | 0 |
| 2 | 19 | 19 | 1042 ms | 2492 ms | 0 |
| 3 | 23 | 23 | 2580 ms | 5520 ms | 0 |

原先三轮合计 24 次慢 500，本次三轮 **63 次注册全部 200**，
登录后的业务请求没有 HTTP 4xx/5xx。未登录时探测 session 的预期 401 单独排除。
另外在运行 API 中，以禁止调用供源的进程内探针读取四个已过期完整 Yahoo 目录：
quotes `resolve` 用时 2.7–28.4 ms，全部保留 `adjusted` 口径，无元信息网络调用。

测量限制：service worker 禁用；每轮阻止三次曲线 prepare，并阻止通知观察写入。
因此只证明注册错误修复及这组页面切换可用；不能替代完整曲线预热、真机通知、
APK 覆盖升级或 Yahoo 新鲜报价验收。三轮长任务总时长为 395/500/699 ms，
原测量为 340/356/583 ms；输入不同且包含观测开销，不据此宣称 CPU 性能提升。

### 操作与回退

正常操作入口：`mw-dev status`、`mw-dev up`；定向启停 API：

```sh
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps api
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop api
```

配置及容器私有留档：
`~/.local/share/market-watch-dev/updates/yahoo-stream-metadata-20261204/`。
回退仅将当前持久配置的 API image 改回上面的旧 ID，再定向 `up`；
先核对没有后续其他任务更新，不覆盖整份旧配置。未执行回退或停止。

现有周末至周一观察继续，截止 2026-12-07 08:00 北京时间；此次 API 替换须计入观察背景。
Android 真机清单由用户操作反馈，仍待验收。不涉及生产合并/tag/部署。
