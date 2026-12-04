# 自建品种历史与基线轮换修复

## 范围与基线

从已部署 EURUSD 修复 `245c4f68` 创建独立分支 `fix/managed-health-20261123`，保留该基线的手机、图表、告警、PAIO 和实时恢复能力。实现提交 `bd1d1c9f`。

F1：涉及历史维护调度与自动基线激活两个重要后台链路；不改变 schema、已发布价格格式或真实规则配置。最小验收覆盖原生归档流程、延迟发布、固定价格保护、PostgreSQL 并发锁与旧修订继续服务，再在 Ubuntu 持久开发实例复查。未涉及生产应用发布或通知测试。

## 原因与修复

### 小米01810：源端晚发布后没有再次维护

11月23日10:00 UTC 的真实维护请求成功，实际来源观测只有1447条，最新仍是11月20日。稍后的同源新浪 `stock_hk_daily` 只读请求已返回11月23日；这是成功但过早的源快照，不能仅凭 published 认定已维护到今天。

对 AKShare 股票 D1 的每日维护，在请求截止和实际观测均已过当地收盘、实际历史末日仍早于当天时，保留有效发布结果，并以现有调度安排3小时后的复查，每个当地日期最多两次。源数据到齐后恢复原每日计划。非交易日不判缺数、不造K线；工作日节假日也最多补查两次。开盘前、周末、分钟/期货、间隔维护、一次性任务不启用该提示。没有增加新队列或常驻轮询。

重试日期/次数属于运行进度，不进入维护配置版本哈希；保存未改变的配置保留进度。集成测试验证原有归档版本不变，新版本补入当天 D1，并生成 W1/MN。

### 黄金：保护门槛与锁顺序

数据库日志确认实际发生过两类死锁：dataset 的 FOR UPDATE 与成对 FOR SHARE 相互等待；父/候选 preparation 的加锁顺序互相等待。原先准备检查先持历史 dataset、激活先持单个候选 preparation，而尾部刷新又直接持 preparation，后续再扩大锁范围。

- 准备检查、尾部刷新和激活都先按稳定顺序取得历史/实时 dataset 与 composite，再持 preparation。
- 激活一次按修订顺序锁定本组合的 preparation，包括随后要冻结的候选，不先单独拿候选再拿父修订。
- 自动化在创建/更新候选前检查固定价格告警保护；已 shadow_ready 的窗口也提前跳过。最终事务仍复核最新规则，保护不是一次性缓存。
- 自动候选因新确认输入而暂未就绪时，作为正常暂缓处理；不消耗激活尝试，不把它持续记录为激活失败。其他激活故障仍按原失败审计处理。

黄金当前存在绑定旧基线的固定价格告警，因此仍应保留旧基线并暂缓轮换。本修复不暂停、重建或改绑该告警，不强制绕过保护。短期延期不等于行情不更新；原有30天窗口到期预警仍保留。

## 测试

全部在 Ubuntu Docker，故障/并发测试只使用任务独立 PostgreSQL：无对外端口、独立 internal 网络、512MiB tmpfs，不向持久开发库注入故障。

- SQLite 功能回归：86 passed，涵盖维护归档、基线轮换、调度、激活及新增延迟发布流程。
- 隔离 PostgreSQL：63 passed，涵盖自动轮换、激活/告警竞争、尾部刷新与激活竞争、原生历史模式。
- 最终镜像已安装包（无 PYTHONPATH 源码覆盖）：72 passed。
- Ruff 与 git diff --check 通过。

测试数据库完成 dump、实际恢复与非空探针校验后，已定向移除本任务临时容器和网络。

## 部署和真实验证

运行主机：Ubuntu 本机 Docker `mw-dev`；业务数据库仍使用既有 Unraid 开发数据库。访问地址：<https://quant.kookvv.com:8443/m/>。

候选镜像：`sha256:f291065d5a9587d348d939322f68e817889447e8efb7c6b69a6814fe8afa9359`。2026-11-23 15:48:36 UTC 定向更新 api、market-runtime、data-worker。三服务实际安装的7个修改模块哈希与工作树完全一致，环境变量按键值保持一致。web、notification-worker、ntfy、tls 容器均未重建。

持久启动/停止命令：

```sh
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps api market-runtime data-worker
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop api market-runtime data-worker
```

回退只替换上述配置的三个 image：api/market-runtime 原为 `sha256:3c3f3ce32ebb9a500bd11ee33690a687c206500f1eb5eede693d4ba245f266ad`，data-worker 原为 `sha256:233bb3384e3196ac8a0add86e7500d8e4b424f4cd1dcf099ea4668b3a5a2a845`，再定向启动。不整体恢复旧配置，不还原数据库。

真实验证结果：

- 通过认证 HTTPS 的正式维护提交接口，为小米创建一次普通 update，由原 data-worker 执行；没有直接写价格、替换历史或另跑 importer。当天 D1 已发布，交易日期11月23日、收盘27.52，W1/MN 同步生成。域名下的数据页接口返回新版本 available/published。
- 15:49:48–15:51:48 UTC 五次采样，9个品种报价序列全部推进，确认前沿推进2–3分钟，最终全部 quote/candle/recovery ready；81个接续周期全部 caught_up。NZDUSD 重启后首样本为 recovering，后四次 healthy；其余8个五次均 healthy。报价年龄0.67–7.53秒，无确认/连接错误。
- 截至15:53:28 UTC，部署后近5分钟内 PostgreSQL ERROR/死锁均为0，轮换和激活失败均为0。这是本次观察区间的结果，不代表上游永久不发生故障。
- 12个真实告警的 ID、状态、版本、控制版本、运行轮次、触发次数完全一致；17个不可变规则版本的配置与来源身份哈希完全一致，全部 composite 活动修订未改变。21个自建品种均 available。

脱敏运行结果见 [runtime.json](runtime.json)。原始状态、配置留档、维护任务和测试备份位于本机私有目录 `~/.local/share/market-watch-dev/updates/managed-health-20261123/`，不提交凭据或完整运行配置。
