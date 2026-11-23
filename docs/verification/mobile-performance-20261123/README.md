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

新增 `web/tests/mobile-watch-performance.browser.cjs` 使用实际构建 UI 与显式 API 夹具。原部署构建在 60 次报价后写入 60 次，修复构建写入 1 次；两行列表中，未变化行重新格式化次数为 0，最新报价正确显示。覆盖隐藏页面接续、后台 flush、快照参数与旧响应拒绝。

通知空轮询测试在原源码因多余写入失败，修复后通过；连续批次的游标及两条交易告警均完整保存。API 精度测试原来缺字段失败，修复后通过。

已通过：

- Docker 完整前端构建（TypeScript、Vite、专业图表 native bundle、手机壳）。
- 后端 snapshot / quote identity / session contract / shared waiting：35 passed。
- notifications-runtime、notifications-persistence、notice-reliability、mobile-resume、mobile-logs、mobile-sparklines、mobile-alert-price-timezone。
- mobile-watch-resume.browser：乱序 HTTP/SSE、完整曲线恢复及前后台。
- mobile-chart-resume：当前柱、generation 隔离，桌面保持原路径。
- mobile-watch.browser：真实构建页面的导航连接保留、后台暂停/恢复、抽屉、分组、冲突、搜索及 375/412px 大字号，浏览器错误为 0。

视觉和部署对照证据完成后追加。夹具验证不能代替 Android 真机手感、系统通知或真实供源稳定性验证。

## 性能证据边界

原诊断证据私存于 `~/.local/share/market-watch-dev/diagnostics/app-lag-20261123/`。4 倍 CPU 减速的原场景在排除前 11 秒后记录到 28 个长任务、总计 2173ms、最大 174ms；全程 183 次 IndexedDB put。行情输入随时间变化，不应将跨轮差值当成真实手机的确定提升百分比。
