# 本次真实 Demo 故障驱动留档

这些脚本会通过独立 Windows EA 执行真实券商 Demo 交易，不能作为普通测试自动运行。
本次运行已获用户授权；默认仍禁止实盘、生产和 mw-dev 持久数据库故障注入。

成功入口为 `fault_backend.py`，在 Ubuntu Docker、既有隔离 PG 网络和测试env运行，
只允许 PostgreSQL `*_test` 并创建独立随机 schema。`/private` 使用700目录和600文件，
`fault-run.json` 仅在本地包含精确 Demo identity 与现有开发 generation；不随代码提供。
privilege必须与700目录所有者一致（本次 `--user 1000:1000`），不可为方便开放私有目录。
`/evidence` 是明确的输出目录，`/src`只读挂载本工作树。

先暂停正常计划入场、禁用开发账户、核对0订单/0在途，再用既有control.ps1精确停止正常桥接，
确认没有第二个FileTerminal。`fault_terminal.py` 传到独立安装的 Private/closure-fault-terminal.py；
`fault_relay.py` 在Ubuntu任务私有目录启动，通过ssh win-think单独进程和Unix socket转发。
不要读取/打印/复制桥接token到证据，不删除journal、lock、result或generation。

运行后端驱动前先复核全部路径、identity和generation；不要盲目复跑失败驱动。
任何券商回报未知或中途异常，先保留现场核对原UUID，不得再次创建入场。
第一次generation与已释放的EA代次相等，重连加1；正常开发桥接恢复后也为下一代，
不通过修改持久开发数据库或删除EA generation来适配测试。

完成必须验证broker0订单、原UUID恢复和新历史只有一个ticket，然后恢复正常桥接；
开发账户及EA权限最终关闭。本次成功schema和结果保留，未删永久数据。
ASGI WebSocket与SSH执行进程重建的范围见上级README，不宣称公网WSS故障。
