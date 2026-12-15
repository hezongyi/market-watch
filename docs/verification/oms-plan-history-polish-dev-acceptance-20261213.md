# OMS 计划与订单入口打磨验收

日期：2026-12-13  
源码基线：`d6887811` 加本次交易页修改  
开发实例：`mw-dev`

## 修改

- 订单详情在关联计划下显示计划当前的 OMS 下一步和计划保护状态。保护冲突、已确认、等待回执和保留原止损使用现有计划/券商状态；缺少保护状态时提示查看计划详情。
- 新建菜单的持仓托管先打开当前账户的持仓选择器。选择订单后直接打开原有托管表单，沿用原风险审查、审阅和批准路径。
- 未新增 API、数据库迁移或交易执行逻辑。

## 验证

- `npm run build` 通过，mobile bundle 有项目既有的 500 kB 体积提示。
- `MOBILE_MANAGE_ONLY=1 node tests/mobile-trading.browser.cjs` 通过，合成账户选中持仓并进入现有托管表单，后续仅走测试夹具请求，没有连接券商或创建真实订单。
- `MOBILE_PLAN_UI_ONLY=1 node tests/mobile-trading.browser.cjs` 通过，覆盖计划列表和订单关联历史的 320/375/412px、浅深主题及 14/21px 字号矩阵。
- 完整 `node tests/mobile-trading.browser.cjs` 的交易页相关步骤已运行通过，后续在“更多”页寻找“数据管理”链接时超时（第 757 行）。该失败发生在本次交易页断言之后，未据此声称完整套件通过。
- `git diff --check` 通过。
- 仅替换 `mw-dev` Web 容器。镜像 `market-watch-web:oms-plan-history-polish-20261213`。API、workers、数据库、TLS、通知服务和持久挂载未重建。未进行数据库备份或迁移。
- 开发域名 `/m/trading` 返回 HTTP 200，部署后入口 JavaScript、provider 资源及 CSS 返回 HTTP 200；线上 JS 包含本次下一步、保护状态和持仓选择器文案。Nginx 配置检查通过。
- 本轮没有取得部署后认证浏览器会话，因此线上验收限于容器、资源和路由检查。界面交互依据上述合成浏览器回归验证。未提交交易操作。

## 回退

将 `mw-dev` 持久 Compose 配置中的 Web 镜像恢复为 `market-watch-web:oms-plan-history-dev-20261213`，只重建 Web 服务。数据库和其他服务无需回退。
