# 手机端卡顿修复与验收

## 范围与基线

F0：手机端更新与只读报价路径优化，API 补回兼容的 `display_precision` 字段；无 schema 或持久格式迁移。Ubuntu 持久开发实例 `mw-dev` 验收，不部署生产，不重建数据库，不改变真实规则或发送测试通知。

候选从开发集成版本 `47efa86c` 创建，再合并 `origin/main@f6ce9d33`，保留额外告警/时区功能。部署前实际 API/worker 镜像为 `233bb3384e31`、Web 为 `92a89282632a`。

## 实现

- 自选拆成 memo 行，报价同帧合并发布；隐藏页面持续接收内存行情，返回时立即展示最新值。
- 报价磁盘快照最多每秒一次，切后台/离开/卸载立即 flush，保留 profile generation 隔离及 HTTP/SSE 顺序检查。
- 缓存价格格式化器；等宽数字仅在文本形状或容器尺寸变化时测量字号。保留精度、尾零、分数 pip、列宽、sparkline 几何/采样/配色。
- 有 SSE 的品种从服务端快照读取，避免普通报价批次被上游请求阻塞；无 SSE 的 AKShare/Tencent 保留原读取路径。API 快照补回价格精度。
- App 根组件只订阅通知未读数；空轮询保留历史引用并跳过缓存重写。手机追赶每批 50 条、每轮一批、100ms 后继续，逐批原子保存记录与游标；桌面策略不变。

## 确定性回归

新增 `web/tests/mobile-watch-performance.browser.cjs` 使用实际构建 UI 与显式 API 夹具。原部署构建在 60 次报价后写入 60 次，修复构建写入 1 次；三行混合来源列表中，未变化行重新格式化次数为 0，最新报价正确显示。覆盖隐藏页面接续、后台 flush、快照参数与旧响应拒绝。

通知空轮询测试在原源码因多余写入失败，修复后通过；连续批次的游标及两条交易告警均完整保存。API 精度测试原来缺字段失败，修复后通过。

已通过：

- Docker 完整前端构建（TypeScript、Vite、专业图表 native bundle、手机壳）。
- 后端 snapshot / quote identity / session contract / shared waiting：35 passed。
- notifications-runtime、notifications-persistence、notice-reliability、mobile-resume、mobile-logs、mobile-sparklines、mobile-alert-price-timezone。
- mobile-watch-resume.browser：乱序 HTTP/SSE、完整曲线恢复及前后台。
- mobile-chart-resume：当前柱、generation 隔离，桌面保持原路径。
- mobile-watch.browser：真实构建页面的导航连接保留、后台暂停/恢复、抽屉、分组、冲突、搜索及 375/412px 大字号，浏览器错误为 0。
- A07 截图分段验收：8 组布局、28 张深浅/大字号控件截图、下拉刷新（历史请求仍挂起时及时收回）、离线缓存、前一日/当前交易时段、空态、错误、更新及冷启动。两处旧夹具修正：多页新增刷新节点后限定 Watch 选择器；开盘两分钟的报价与历史时间对齐，避免夹具追加一条当前时间的孤立报价。未改 sparkline 业务实现。分段复用了前次已通过的控件截图，并重跑其余段落，错误为 0。

脱敏夹具证据：[布局尺寸](proof.json)、[深色 412px](app-dark-412-14.png)、[浅色 375px / 150% 字号](app-light-375-21.png)。实际用户数据页面截图仅私存。

夹具验证不能代替 Android 真机手感、系统通知或真实供源稳定性验证。

## 性能证据边界

原诊断证据私存于 `~/.local/share/market-watch-dev/diagnostics/app-lag-20261123/`。4 倍 CPU 减速的原场景在排除前 11 秒后记录到 28 个长任务、总计 2173ms、最大 174ms；全程 183 次 IndexedDB put。行情输入随时间变化，不应将跨轮差值当成真实手机的确定提升百分比。

部署后同场景（2026-11-23 02:28 UTC）为 6 个稳态长任务、总计 541ms、最大 144ms；全程 56 次 put、64 次 IDB open、169 条 SSE、1603 条 DOM mutation。浏览器错误为 0。统计见 [performance-comparison.json](performance-comparison.json)。测试时另有轻量视觉夹具浏览器活动；没有进行构建。不存在逐笔完全相同的实时输入，不作手机性能百分比承诺，仍有长任务可见。

02:41 UTC 另以原探针逐字复测（不加中途截图）：7 个稳态长任务、总计 776ms、最大 178ms；54 次 put、132 条 SSE、1712 条 mutation，错误为 0。两轮均明显减少重复工作，但单个最慢任务没有稳定改善，不能宣称消除所有卡顿。

## 实际部署与业务检查

运行主机：Ubuntu 本机 Docker `mw-dev`；数据库继续使用原 Unraid 数据库。访问地址：<https://quant.kookvv.com:8443/m/>。

- 源码提交：`7e4b17bf`。
- Web：`sha256:e7ca008bd4a47a4cd7d1183f35ce4941b307d4dcf1b2d486a7d1ae77724e4eba`。
- API：`sha256:7cd7a237332dbe2f90d97937142b577d77bbc3d4bd647aa1609268569d96bba1`。
- 实际手机壳：`31ee20268fccec0f`，手机样式文件仍为 `mobile-BmPRaa9L.css`。

均通过 `mw-docker build` 构建，仅定向替换 Web/API，其他 service 配置不变。data-worker、market-runtime、notification-worker、ntfy、TLS 的容器 ID、env、挂载均保持一致。部署前后 12 条规则的版本/状态/次数、17 条不可变规则配置的 hash、423 个历史版本的 hash 保持一致。用户设置 hash 无变化；发生变化的 Preference 键均为心跳、确认状态、轮换/保留游标和供源运行槽。

同域名使用可信 HTTPS 和真实登录验收：ready/session、数据摘要、通知历史、APK 更新清单均 200；12 行自选正常装载，跨页无浏览器异常。实际服务端快照请求约 371ms，12 行原生/自建报价均返回，所有原生品种带正确精度（外汇 5/日元 3/美股 2）。此数为本次采样；不代表上游持续可用。首次快照中的美股状态为 pending，后续实时页面能显示原生美股历史曲线，未将 pending 伪装为新鲜。

配置、原容器 inspect、前后业务审计、运行浏览器轨迹及回退镜像引用私存于 `~/.local/share/market-watch-dev/updates/mobile-perf-20261123/`，不提交凭据和许可库。旧镜像保留。

持久操作入口（当前配置已同步候选）：

```bash
docker compose -p mw-dev \
  -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json \
  up -d --no-build --no-deps api web
# 如需停止这两个服务：同一 compose 参数后使用 stop api web。
```

回退只将上述 run.json 的 api/web image 字段分别恢复为旧 `233bb3384e31…` / `92a89282632a…` 完整引用，再定向执行相同 up。不要整体恢复旧配置覆盖其他任务的新配置；无需数据库回滚。

现有 APK 可加载本轮网页更新，不需要新安装包。最终触摸手感及长时间使用仍需用户真机确认。
