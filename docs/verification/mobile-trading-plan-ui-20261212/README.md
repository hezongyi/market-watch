# 交易计划 A 分组列表与 B 值守进度 · PR 草案

目标为本地 feat/v22（c77dc03a），实现提交 6d4b1f38。F0，兼容现有接口的手机 UI 调整。最小检查为公开构建、交易格式与浏览器测试、专项交互和 Ubuntu Docker R1 冒烟。

采用[批准预览](https://pages.kookvv.com:8443/versions/262b1f3ae1ad333a17c910a04e73e2b4/20261212T214304-ca2d336acc/)的 A 列表和 B 时间线。未引入演示数据、变体选择器或 C 表格。实施和交付均复核活动分支。验证使用 c77dc03a 的 web 快照加七个实现与测试文件，逐文件比对，排除并行编辑的订单和历史页面。

## 状态映射与自审

| 分组 | 依据 |
| --- | --- |
| 需要处理 | unknown 命令、监督 unknown 或 RESULT_UNKNOWN 优先，然后是 needs_review、数量或保护冲突、无法匹配正常等待的未决指令、blocked 或 interrupted，再到草稿、待批准版本和已批准待启用。未知生命周期保守显示待确认。 |
| 正在值守 | 正常 pending、accepted、dispatched、executing 等待回执。active 下 waiting、watching、已成交保护和 expiring 继续展示服务端动作。 |
| 已暂停 | paused_entries、paused 和仍允许重新激活的 stopped，默认折叠。 |
| 已结束计划 | completed、expired、archived，默认折叠。未决异常优先于折叠。 |

数量按已加载记录计算。账户 state 列表不含 broker_review 和 timeline，打开原抽屉后按账户和计划读取详情才展示这些证据。时间线先列当前动作，预计时间仅用于对应的 watch.next。最近检查、评估和服务端事件按时间倒序，前三项以外折叠。历史事件按事件自身标注，未借用命令最终状态。无时间的旧计划不补时间。沿用 displayTime。

未修改 OMS、交易 API、账户权限、幂等键或审批顺序。展开管理时操作跟随正文滚动，收起时操作区吸底。原管理动作保留既有校验和确认行为。未知结果提示在 MT4 核对，执行记录保留日志指引，无重发入口。

## 本机验收

quant-server 的 Ubuntu Docker 复用 market-watch-browser:mt4-mobile-mvp-20261206 和 Chromium 1243。容器内临时 HTTP 夹具绑定 127.0.0.1 随机端口，路径 /m/trading。以下命令在 web 运行，脚本启动服务，退出自动关闭，docker run --rm 不映射主机端口。仅合成数据，无真实交易、开发实例部署、真机或生产操作。

| 检查 | 结果 |
| --- | --- |
| `npm run build:ui`、`node tests/mobile-trading-format.cjs`、`git diff --check` | 通过。Vite 提示已有大包超过 500 kB。 |
| `MOBILE_PLAN_UI_ONLY=1 node tests/mobile-trading.browser.cjs` | 通过。四组、异常排序、正常等待、旧批准版本、缺字段、空组、空列表、实际分页及去重、未知回执与保护进度。长抽屉滚动、吸底按钮、遮罩、关闭及 mw-mobile-back 事件。模拟预览后审批、激活、暂停、恢复、停止、归档，校验 control 请求账户、版本和幂等键，未调用 commands。 |
| `node tests/mobile-trading.browser.cjs` 及加 `MW_TEST_PROJECTIONS=1` | 两条路径退出码均为 0。公开构建仅验证许可图表缺失提示和重试。 |
| `npm run test:mobile-smoke` | 首次 --network none 使数据页进入离线状态。改用 Docker internal 网络复测，登录、数据、搜索、更多四项均通过。 |

375/412 × 14/21px 根字号 × 深浅主题，列表和详情共 16 张，加保护进度 1 张。检查页面和容器横向溢出，人工复核代表截图。 [列表](plan-list-light-375-14.png) · [大字号](plan-list-dark-375-21.png) · [回执核对](plan-detail-dark-375-21.png) · [成交保护](protection.png)

远端未提供 feat/v22，保留本地 PR 草案。集成前复核最新 v2.2，逐项重放计划改动，再对实际目标分支运行 PR CI。回退可撤销实现提交，未引入数据迁移。
