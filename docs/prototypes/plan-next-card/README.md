# 计划详情 · 下一步卡片

这是仅使用虚构计划的静态预览。整体动作、图表、持仓分别可点击。手机在卡片下方切换场景，桌面使用侧栏。保留此前 27 个场景的分享锚点。

- `scenes.cjs` 定义各场景的全计划条件、持仓和挂单。手数用百分之一手表示。仅同一初始风险下的同一目标展示 R 进度。
- `preview.html` 是页面模板。构建时引用交易页 `plan-overview.css` 中的 V2.3 样式片段。
- `build.cjs` 使用交易页 `EntryChart.tsx` 的 Plot、原趋势线投影和配色。仅在构建内存中将固定入场价位列表替换为计划的关键价位列表，预渲染小图和放大图。发布单个 HTML，不包含交易 API、许可图表库或账户数据。
- `verify.cjs` 检查每一场景的图表、进度条、摘要、交互和视口溢出。输出截图到 /out。

在本目录的 Node 22 Docker 环境运行，保留仓库相对路径，将 NODE_PATH 指向已安装的 web/node_modules，CHROME 指向可执行 Chromium，/out 挂载为可写目录。

```sh
node build.cjs /out/index.html
node verify.cjs /out/index.html
```
