# OMS 概览顺序打磨与开发实例验收

日期：2026-12-13  
开发实例：`mw-dev`  
镜像：`market-watch-web:oms-overview-polish-20261213`

## 修改

- 概览按账户资金与风险、运行摘要、权益趋势、月度盈亏、需要处理事项排列。
- 离线、数据可能过期、首次读取和部分数据提示放在概览内容前方。部分计数用 `≥` 表示已加载下限；离线或未确认数据时显示 `—`，并禁用跳转。
- 归档账户显示只读说明和历史订单/流水入口。没有账户实时快照时不展示推算的资金数字。
- 概览在后台挂载时隐藏自身数据状态提示，避免与当前标签的全局离线提示重复。

## 源码验证

- `npm run build` 通过。构建保留既有 mobile JavaScript bundle 超过 500 kB 的提示。
- `MOBILE_PLAN_UI_ONLY=1 node tests/mobile-trading.browser.cjs` 通过。
- `node tests/mobile-trading.browser.cjs` 完整交易页浏览器套件通过。
- 浏览器夹具覆盖 320/375/412px、浅色/深色、14/21px 根字号、部分数据、离线数字和归档账户历史入口。截图保存在 `/tmp/mw-mobile-trading/overview-*`。
- 测试使用合成账户，无真实券商请求和交易写入。

## 开发实例部署

- Web 镜像构建成功，镜像 ID 为 `sha256:ed92506d66ba9f34579d4f83211691296df81c080620d1c1320fe94f4cb7610e`。构建元数据记录源码基线 `7072566f` 且工作树为 dirty。
- `mw-dev` 持久配置的 `MW_WEB_IMAGE` 已指向新镜像。Web 容器已替换并通过容器健康检查。
- API、交易 worker、market runtime、data worker、notification worker、TLS 和 ntfy 容器 ID 未改变。
- `https://quant.kookvv.com:8443/readyz`、`/m/trading` 及该页引用的新 JS/CSS 资源均返回 HTTP 200。JS 和 CSS 包含本次概览提示的资源标记。
- 本轮没有数据库备份，没有真实订单操作。首次执行 `mw-dev up web` 包装命令时发现它会对整组 Compose 执行检查，并启动已成功退出的迁移容器；随后改用定向 Compose 命令只重建 Web。只读核对的数据库版本仍为 `bk66_oms_plan_history_merge`。
- 定向 Compose 检查创建了未被容器挂载的命名卷 `mw-dev_postgres-data`。该卷未清理，其他数据卷未触碰。
- 没有已认证的真实浏览器会话，故部署后的业务账户交互尚未通过登录页面实测。静态入口、资源、容器健康和本地合成浏览器交互均已验证。

## 回退

将 `/home/quant/.local/share/market-watch-dev/compose.env` 中的 `MW_WEB_IMAGE` 改回 `market-watch-web:oms-plan-history-polish-20261213`，再使用同一 Compose 项目定向重建 `web`。本次部署未更改 API 镜像或数据库结构。
