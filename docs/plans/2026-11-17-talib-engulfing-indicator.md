# 看涨／看跌吞没指标：TA-Lib CDLENGULFING 实施方案

日期：2026-11-17。状态：已接入[待实现清单](pending/README.md)，待实施（尚未开始）。优先级未另行指定，不调整其他项目的既有优先级。

## 1. 目标与范围

用户选定实现 TA-Lib 的 `CDLENGULFING`，复用项目已有 TA-Lib 依赖，提供可搜索、可添加的图表指标，并让现有告警条件能够引用同一份输出。只识别实体吞没，不附加趋势、ATR、位置或成交量过滤，不扩展其他蜡烛形态。

以下产品与接口细节是本方案的实施默认值：

- 指标名 `CDLENGULFING`，版本 `1`，显示名「吞没形态（TA-Lib）」，别名包含「看涨吞没」「看跌吞没」「Engulfing」。无计算参数。
- 输入为同来源、同品种、同周期的有效 OHLC，保留来源原始价格精度。不沿用头寸计算工具的 4/2 位输入精度，也不先按 pip 四舍五入。
- 数值输出为单列 `value`，保留原生 `-100/-80/0/80/100`，不转为概率或信心分。
- 主图在形态完成的当前柱标注看涨／看跌，方向用文字或形状区分，兼容深浅主题；详情保留原始编码。`0` 不绘制形态标记，历史不足以 `null` 表示，不能混同无形态。
- 首期只显示、触发已收盘且依赖有效的形态；不提供盘中预览，不让形成中柱推进确认状态。不自动创建或启用任何告警。
- 按既有指标告警流程引用 `value`：看涨 `>0`，看跌 `<0`；只选两端严格吞没可分别使用 `=100`／`=-100`（采用现有条件编辑器支持的等价写法）。连续两根分别成立时按现有逐柱收盘／去重规则处理，不强制改为穿越零轴。
- 保持各行情来源的周期能力和原有身份区分，不为此创建自建品种、开启实时或历史维护。未来简报可复用该指标；本项不修改[简报框架首期范围](2026-11-17-market-briefing-framework.md)，不提前实现机会栏目。

## 2. 固定算法口径

`t` 为当前柱、`p=t-1` 为前柱；`O/H/L/C` 为开高低收。按 TA-Lib 颜色宏，`C>=O` 的颜色为 `+1`，否则为 `-1`。

### 看涨吞没

同时满足：

```text
C[p] < O[p]
C[t] >= O[t]
O[t] <= C[p]
C[t] >= O[p]
并且 O[t] < C[p] 或 C[t] > O[p] 至少一项成立
```

### 看跌吞没

同时满足：

```text
C[p] >= O[p]
C[t] < O[t]
O[t] >= C[p]
C[t] <= O[p]
并且 O[t] > C[p] 或 C[t] < O[p] 至少一项成立
```

满足上述方向条件后，两端严格越过输出方向乘 `100`；恰一端相等输出方向乘 `80`。两端均相等、不符合方向或未覆盖前实体，输出 `0`。

不要求 high/low 外包、影线比例、实体平均长度或前置趋势。前一根 `O=C` 在源码中按阳线颜色参与，因此可能被当前阴线吞没；不能自行过滤这类零实体柱。

官方 C `lookback=2`：判定只使用当前与前一根，但标准库最早从零基下标 2 输出，即首次需要 3 根有效输入。批量与增量都遵循该初始化边界；Python 包前缀返回的整数 `0` 不能冒充已初始化结果。来源确认与依赖缺口沿用项目既有规则；普通外汇缺少少量 M1 不新增严格完整性门槛。

实现时在候选 Docker 环境核查固定 Python `TA-Lib==0.6.8` 的实际 C 核心版本及 `lookback`。不为了新增这个已有函数升级依赖；若当前运行版本与以上口径冲突，先记录差异并澄清范围。

官方依据（固定 C v0.6.4，研究已与 v0.8.3 对照核心判定）：

- [吞没判定源码](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLENGULFING.c#L211)
- [颜色与 OHLC 宏](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_utility.h#L327)

## 3. 仓库基线与集成位置

文档基线 `main@1f2005c3`；集中方案工作树 `market-watch-briefing-analysis-20261117`，分支 `docs/market-briefing-analysis-20261117`。本次只新增方案并更新索引。实施另建独立工作树，先核对最新远端与接口变化，保留现有未提交方案。

| 文件／模块 | 实施内容 |
| --- | --- |
| `pyproject.toml`、`requirements.lock` | 核对现有依赖，不增加包 |
| `backend/alerts/chart_indicators.py` | 注册目录、OHLC 输入顺序、批量 `talib.CDLENGULFING`、输出和历史要求；处理整数前缀与未完成柱 |
| `backend/alerts/engulfing.py`（拟新建） | 仅封装本指标所需元信息、有限状态与精确规则；批量以现有 TA-Lib 为依据，不建通用形态平台 |
| `backend/alerts/indicator_state.py` | 支持有限滚动状态、初始化、确认推进和检查点恢复；与全量 TA-Lib 输出一致 |
| `backend/alerts/fixed_indicators.py`、`observed_indicators.py`、`fixed_indicator_display.py` | 检查现有固定产物、原生行情和显示路径能消费新指标；仅补必要分支 |
| `backend/alerts/provider_indicator_inputs.py`、`managed_indicator_inputs.py` | 核实 open 未丢失，来源身份、确认与缺口语义不变 |
| `advanced-host/indicators.js`、`indicator-coordinator.js` | 指标搜索／创建／保存恢复、主图形态标记和选择清理；沿用已有渲染模式，仅在需要时增加本指标专用 render profile |
| 现有告警目录与求值消费者 | 由 `/advanced/catalog`（实际路由在实施时核实）追踪引用，确保可选 `value`，信号编码不当作价格；无需另建通知服务 |
| `backend/tests/test_engulfing.py`、`web/tests/engulfing-indicator.browser.cjs`（拟新建） | 边界、状态与用户实际操作验证 |

## 4. 实施顺序

1. 阅读 AGENTS 与实施涉及的手机／图表 UI 技能；核对远端、现有目录、原生渲染和告警接口。检查 Ubuntu `mw-dev` 当前候选与资源，不能覆盖其他任务。
2. 在 Ubuntu Docker 候选工具环境核实 TA-Lib 版本／原生输出，准备下节边界样本。测试入口先创建，再执行；不得使用宿主机运行应用测试。
3. 注册指标并接通批量与有限状态计算、确认边界、依赖证据、历史分页与检查点。新增指标拥有稳定算法标识，旧指标检查点和缓存身份保持兼容；不因新增指标重置全部旧产物。
4. 接入主图标记、目录说明、保存恢复和告警数值选择。标记属于指标生命周期，不写用户绘图、不进入绘图撤销栈；删指标、换品种／周期后正确清理。Python 是数值来源，JS 不复制一套吞没算法。
5. 完成精确样本、增量与分页一致性、图表和告警回归；按实际差异分类。规划文档属 P0；实施涉及重要告警／检查点链路暂按 F1 准备兼容性及独立审查，实际纯兼容改动可按 AGENTS 复核分类。
6. 通过后在 Ubuntu 本机持久 `mw-dev` 做适用 R1 验收，记录候选、回退、截图与实际地址。真实手机 topic 发测试通知需专门授权；使用隔离替身验证投递。合并 main、正式 tag、Unraid 发布按 AGENTS 检查点处理。

## 5. 验收条件与检查命令

- 确认精确输出 `+100/+80/-100/-80/0`；两种方向均覆盖开盘端相等、收盘端相等、两端相等、同颜色、未完全包住、影线未外包但实体满足，以及前一根零实体的源码边界。
- 首两根未初始化；第 3 根起正确输出；历史分页边界、检查点重启、逐根与全量结果一致。确认中的价格变化不产生正式标记／通知，收盘后恰一次，连续形态不被误作仅首次穿零。
- 输入价格保留来源精度，含外汇第五位与 JPY 第三位差异样本；不人为加 epsilon 或 tick 容差。
- 主图方向可辨认，显示在当前形态完成柱；桌面和手机图表、深浅主题、关闭／删除／切换／模板恢复均正确。不误把 `80/100` 标为概率或价格。
- 在现有支持的自建、固定／组合及原生来源路径上核实一致性；不支持的周期仍明确不可用，不通过隐式补行情扩大能力。

实施步骤 2 需准备带任务归属的 Docker 工具服务、锁定依赖、候选源码挂载与浏览器运行方式；若需要 PostgreSQL 测试，仅用隔离库。以下是该工具容器内执行的命令，不在本轮运行：

```bash
python -m pytest -q backend/tests/test_engulfing.py backend/tests/test_chart_indicator_contract.py backend/tests/test_indicator_state.py
python -m ruff check backend/alerts/engulfing.py backend/alerts/chart_indicators.py backend/alerts/indicator_state.py
# 在 web 工作目录；新增浏览器脚本须先适配本项目现有认证／候选地址约定。
npm run build
node tests/engulfing-indicator.browser.cjs
```

构建通过 `mw-docker build`／`compose-build` 指定本任务 task、project 和 purpose，具体入口见 [Ubuntu Docker 说明](../../deploy/ubuntu/README.md)。验收期间保留开发库、凭据和供源配置，不自动开通知或停止其他任务。最终交付候选、实际命令与结果、回退入口及 Draft PR；未实际执行的真机验收必须单列。

## 6. 执行 Agent 启动指令

> 按 AGENTS.md 和 docs/plans/2026-11-17-talib-engulfing-indicator.md 实现 CDLENGULFING。先核对远端及候选运行版本，复用现有 TA-Lib，保持 ±80/±100、lookback 与确认边界，完成图表、告警引用、相关测试、兼容审查和 Ubuntu Docker 验收。不要扩展其他形态或简报栏目；未获授权不合并 main、不发布生产、不发送真实手机测试推送。
