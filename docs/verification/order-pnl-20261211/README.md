# 订单盈亏分布与临时品种筛选

风险分类 F0：仅兼容的手机 UI 与只读数据查询；不改 schema、EA、后端和交易写入流程。使用 Ubuntu 本机 Docker 构建和浏览器验收；不宣称 Android 真机通过。

## 已确认的交互

- 订单标签右上用 LayoutGrid 打开「盈亏分布」，历史继续用 ListFilter，新建交易计划保留在计划及概览入口。
- 默认 A 等宽色块，抽屉右上图标切换 B 面积布局，localStorage 保存布局偏好。B 以可读性为先、面积只大致体现贡献，最小120px高；大字号自动单列，长金额适配字号，均可滚动。
- 合计按 position 订单的带符号 profit + commission + swap 用定点十进制累加。盈利/亏损先按单笔统计，避免同品种净额掩盖亏损；列表同步改成净浮盈亏，详情保留原始利润及费用并增加净值。
- 未知/缺失费用不视作0，说明未计入笔数；全未知显示「未知」。挂单不计盈亏，仅有挂单品种单列。
- 点品种收起抽屉，并临时筛选订单列表的持仓和挂单。品种标签可清除；切账户清除，历史筛选不受影响。抽屉始终显示整个当前账户。
- 多页订单通过只读 state 接口补齐，同 generation/observed_at/captured_at 才合并。未读全不显示完整合计，失败可重试，有旧完整结果保留；断连或快照过期注明最后统计时间。
- 筛选后的分页末尾订单可照常打开现有详情，不需要加载不相关品种。

## 验证

构建：`mw-docker build --repo . --component web --context . --file web/Dockerfile --task mw-order-pnl-20261211 --project mw-dev --purpose development --tag market-watch-web:order-pnl-20261211`。

同一浏览器夹具 `web/tests/mobile-trading.browser.cjs`，`MOBILE_PNL_ONLY=1` 为专项：混合同品种盈亏与费用、零值/未知、全未知、仅挂单、账户币种、A/B持久化、清除筛选、账户隔离、实时刷新、201笔分页与代次冲突、375/412深浅主题及14/21px字号。另运行完整交易页回归。截图是模拟数据，不包含真实账户。

真实开发验收只读取模拟/实盘账户和持仓，校验合计、布局切换和品种筛选，无交易写入；真实账户截图仅留私有临时目录。

## 部署及回退

目标：Ubuntu `mw-dev`，https://192.168.7.232:18443/m/trading 。仅更新 Web 服务，保留 API/worker、数据库、凭据、APK下载及旧壳资源挂载。

持久 Compose：`/home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。

启动：`docker compose -p mw-dev -f /home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-deps --no-build web`。

停止该服务：同一前缀 `stop web`；不要 `down` 整个共享实例。

回退旧 Web image：`sha256:4993270d43ec8f93f2b764fbf54c673ba9942fa47c509660a99ffbe173087e4b`。仅替换当前 run.json 的 web.image，保留其他服务和静态资源挂载，再定向 up web。部署前配置备份 `run.archive-before-order-pnl-20261211.json`，不要整体覆盖新配置。


最终候选 Web：`sha256:a18f77d1baf365969edd444c061fdebfc9be7e499b4f2d45587b15b851ce17ca`，2026-12-11 00:32 UTC 部署。

验收日志：`/tmp/mw-order-pnl-focused.log`（最终候选专项通过）、`/tmp/mw-order-pnl-full.log`（同功能版本整页回归通过；随后打磨长金额字号、快照过期说明及 B 布局奇数品种的面积顺序，再完成最终专项）；构建日志 `/tmp/mw-order-pnl-build.log`。随附三张合成数据布局截图。

API readyz ready、nginx -t 通过。API 与 trading-worker 的容器 ID、镜像和启动时间核对与部署前一致。

B 最终采用同宽列及按盈亏绝对值分档的行跨度，保留最小可读面积，不通过拉伸末行或列尾填满空白；专项增加奇数品种时面积大小顺序断言。

最终真实开发只读验收日志 `/tmp/mw-order-pnl-deployed.log`：demo/live 均通过账户净盈亏核对、布局切换、品种临时筛选和清除；无交易写入或 pageerror。真实截图在 `/tmp/mw-order-pnl-real-evidence`，未提交。最终 nginx -t 与 API readyz 再次通过。
