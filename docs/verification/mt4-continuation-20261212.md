# MT4 实时接续开发验收

2026-12-12 UTC，Ubuntu Docker 项目 mw-dev，手机入口 https://quant.kookvv.com:8443/m/data 。

## 已部署

| 服务 | 镜像标签 |
| --- | --- |
| API | mt4-feed4-20261212 |
| trading-worker | mt4-feed3-20261212 |
| market-runtime、data-worker | mt4-feed-20261212 |
| web | mt4-feed2-20261212 |

开发服务使用原 Compose 配置。下列命令只用于计划内启停，停机期间托管会中断。

```bash
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop
```

在 win-think 的两个独立 MT4 目录下，模拟端使用 EA 1.107，实盘端保留原 1.104 的三品种交易逻辑，仅在 Publish 前引用 MinuteHistory.mqh，并在快照末尾追加 MinuteHistory(symbols)。两端编译均为零错误零警告。通过原交互式计划任务逐台重启，两端快照均有 mt4_minutes。无新收盘数据时该字段为空对象。

## 实测与限制

- 已运行 220 项后端测试，包括 PostgreSQL 毫秒时间戳、临时柱容量及模拟与实盘账户隔离。手机数据设置夹具通过 375/412 像素、深浅主题、100%/150% 字号检查。未验收 Android 真机。
- 图表搜索已返回 BTCUSD 模拟接续。M1、H4、D1 当前柱随报价更新。修复跨分钟取到旧柱之后，09:28、09:29 两次检查均已获得上一分钟的完整收盘数据。UTC 日界不变。现有 BTCUSD 托管计划保留原绑定。
- 重启前后核对券商订单号、品种、类型、状态、手数、入场价格和止损止盈。模拟端 1 笔挂单、实盘端 4 笔持仓均一致，命令总数未增加，实盘执行保持禁用。
- EURUSD、XAUUSD、USDCAD 在数据页和图表搜索可选 MT4 模拟、MT4 实盘和 OANDA Practice。周六继续保留原 OANDA 展示来源。实盘终端本次未接入 BTCUSD。
- 开市后分账户核对三个品种的 Bid/Ask、收盘 M1、点差、时间戳和 NY17 的 H4/D1 聚合，验证无跨账户回退。确认分钟线到达后方可验证新计划的 MT4 来源，使用模拟账户验证，保持实盘交易关闭。
- MT4 暂时固定历史版本。实时窗口 30 天，需在到期前完善基线轮换。不得用 OANDA 补写 MT4 数据。恢复原展示来源可在数据页选回已保存的 OANDA 配置。若需回退服务，先协调两端快照协议与接续映射，旧后端不支持 mt4_minutes，不能单独降级。
