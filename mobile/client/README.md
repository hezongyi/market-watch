# Market Watch Android WebView 外壳

源码标签与 APK 版本独立。工程最初按 v2.0.6 / A06 创建，不恢复归档 Android 精确提醒工程。当前下载链路与真机步骤见[2026-12-04 验收清单](../../docs/acceptance/mobile-current-20261204.md)。

- Android 显示名称：`Market Watch`。applicationId：`com.kookvv.marketwatch`，versionCode：`10`，versionName：`0.1.9`。
- 工具链：JDK 17、Gradle 8.11.1（wrapper 固定 distribution SHA-256）、AGP 8.9.2、Kotlin 2.1.20、compile/target SDK 35、min SDK 26。
- AndroidX Activity 1.10.1、WebKit 1.13.0。本机 SDK 35 assembleDebug/lintDebug 已通过；Find X8 待用户验收。
- 首次输入可信 HTTPS origin，打开同源 `/m/`。禁止明文、混合内容、文件和 content 访问；主框架网络/HTTP/TLS 失败提供重试与连接设置，证书错误取消；release 禁用 WebView 调试。
- Kotlin 持久保存服务器地址与上次显示主题；Cookie 由 WebView 管理，业务缓存和单图设置只用网页 IndexedDB。
- 主框架、来源限定的 WebMessageListener 协议 v1 用于返回/退出/连接配置/清会话、壳版本及手动应用更新；没有原生业务数据桥。
- 系统栏、刘海与键盘空间由原生容器统一处理并消费 insets；网页使用已避让的 WebView 视口。Android 启动图标和原生连接设置页使用深蓝底金色夜枭标志，适配圆形、圆角方形与系统单色图标。其他候选方案见 `docs/brand/market-watch-android-icon-20261219/`。
- 0.1.3 通过 `appearance-v1` 将网页深浅主题同步到原生安全区和系统图标；浅色背景为 `#f8f9fc`，深色为 `#101317`，保持现有安全区尺寸。
- 0.1.4 将离线可用的原生服务器设置统一为手机端表单风格，支持深浅主题、清空地址、就地校验、键盘连接与返回原服务器；首次配置及更换服务器不自动弹键盘。原有 HTTPS 与切源清会话流程不变。
- 0.1.5 接收 `marketwatch://notification`，以 `singleTask` 复用现有 App。通知仅选择已保存 HTTPS 服务器上的手机页面，不切源、不携带确认凭据，也不自动确认告警。`notification-link-v1` 在首次桥接和热启动时交付白名单路径；登录过期保留落点，有表单时等关闭后进入，专业图表沿用现有离开确认和保存逻辑。

在已安装 SDK 35、JDK 17 且磁盘预算充足的环境执行：

```sh
cd mobile/client
./gradlew :app:assembleDebug :app:lintDebug
```

Debug APK 位于 `app/build/outputs/apk/debug/app-debug.apk`。首次构建通过，lint 为 0 errors / 12 warnings（版本更新建议、中文资源化、图标/备份规则及已做运行时特性检查的提示）；不设 lint baseline。Debug 专用网络安全配置仅为 `192.168.7.232` 增加开发 CA；私钥在 gitignored `.tools/dev-tls/`。Release 不包含该配置或 CA，仍使用系统信任链。首次构建时未配置发行签名；当前已发布 APK 的签名应以实际产物核实，覆盖升级仍需真机验证。不要提交 `local.properties`、签名文件、凭据或完整浏览器状态。

Android 工具链可通过 `ANDROID_HOME`、`GRADLE_USER_HOME` 指向仓库外或已有任务的 SDK/缓存。下载的官方 Gradle 8.11.1 distribution 已校验与 wrapper 相同的 SHA-256。2026-11-17 设备 `adb devices -l` 为空；常规验收使用 Ubuntu 持久开发实例 `https://192.168.7.232:18443`。

Find X8 验收需记录 Android / ColorOS / WebView、APK hash / 签名指纹 / 源码 SHA，以及真实 HTTPS 登录、原生返回/旋转、进程回收、SW/IDB、同签名升级与 ntfy 实收。桌面 Chromium 的触屏模拟不能替代这些项目。

## 应用内手动更新（0.1.2 起）

“更多 → 检查更新”同时检查网页更新和 APK。旧 0.1.1 需要先手动覆盖安装一次。APK 更新仅读取当前可信 HTTPS 服务器的 `/downloads/android-update.json`；不跟随重定向。清单包含包名、递增 versionCode、versionName、同目录 APK 文件名、字节数、SHA-256 和更新说明。

用户确认下载后，校验大小、摘要、包名、版本和与已安装应用相同的签名。下载可以取消；已校验的同一文件可复用。首次需在系统设置允许此应用安装更新，再由 Android 安装界面确认。使用 cacheDir 与 FileProvider，不需要外部存储权限。更换服务器或销毁 Activity 会取消下载；不支持静默安装。

每次交付递增版本、使用同一签名构建，完成 `:app:testDebugUnitTest :app:assembleDebug :app:lintDebug` 和 apksigner 验证，再执行：

```bash
python3 mobile/client/package_update.py --notes '本版更新说明'
```

脚本将 APK 和清单放入 gitignored `web/vendor/downloads/`；随后按仓库规则构建并部署 Web 镜像，安装包与清单一起更新。不要手工填写未构建的版本或摘要。清单响应 `Cache-Control: no-store`，不存在的下载路径返回 404。

切换 worktree 或仅更新网页时，Git 不会恢复这个下载目录。部署前须保留已发布的 APK 与配套清单，校验清单大小、SHA-256、包名、版本和签名；没有原生改动时不要为填补目录重做 APK。Ubuntu 隔离实例可将本任务私有持久目录只读挂载到 `/usr/share/nginx/html/downloads`，并同时写入实际启动与保存的 Compose 配置，避免网页镜像替换后丢失。不能从其他任务推断签名一致，也不能用伪造清单表示“已是最新”。

部署后使用 APK 信任的 CA 验证同源 `/downloads/android-update.json` 返回真实 JSON（200、`Cache-Control: no-store`），清单所指 APK 返回 200 且字节数和 SHA-256 一致，不存在的 APK 返回 404；不能只验证网页 `/m/` 可以打开。生产下载目录的修复仍须按仓库生产授权边界执行。

更新清单边界与网页桥接测试已通过；原生下载、权限跳转、系统安装器及覆盖安装保留数据仍需真机验收，不能以 JVM/Chromium 检查代替。

0.1.6 新增 `marketwatch://briefing/open?origin=<HTTPS origin>&report=<UUID>`，复用已保存服务器校验、登录后落点和脏表单保护；旧通知协议保持不变。正文仅查询已保存报告，不确认告警。

0.1.7 更新 Debug 包信任的开发 CA。已安装的旧版如果因 CA 到期无法连接开发实例，请通过已信任新 CA 的电脑下载 APK，再在手机上覆盖安装。

0.1.8 更新 Android 桌面和原生连接设置页的应用图标。

0.1.9 应用名称改为 Market Watch，选用 A 方案金色夜枭图标。
