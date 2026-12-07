# 逐条告警观察

在手机「告警」的新建或编辑页开启「唤醒交易助手」，可填“到区后看什么”。专业图表的入口在告警编辑器「通知」。手机推送和助手可分别开关。在 MCP 创建或编辑告警时，可在原 config 附加以下对象。关联已有计划时同时给出 ID 和版本，只作观察时的引用。省略整个对象即关闭。

```json
{"assistant_review":{"focus":"回看本次收盘与阈值的距离","plan_id":null,"plan_version":null}}
```

触发详情会显示本次判断和 Codex 会话 ID。以触发时的规则版本为准。助手只能从当时留存的证据解释触发、局限及后续观察点。按 UTC+8 的 ISO 周复用一个观察会话。手机投递和设备实收各自保留。

## Ubuntu 开发实例

1. 先执行 Alembic 增量到 `bh61_alert_reviews`，再更新 API、读取告警配置的行情、数据及通知 worker 和 Web。旧通知的复核字段均为空。回退先停消费者，归档本功能新增规则或编辑关闭开关，保留观察记录。老 worker 采用严格的配置校验，回退前应确认活跃规则的**当前版本**均无 `assistant_review`。
2. 使用实例既有的 TLS CA 和 MCP 签发流程，建立独立的 `mw-dev-observer.json`，格式与交易客户端的连接文件相同，需要 instance、url、ca_file 和 token_file。授权 `alerts:read` 和 `reviews:write`。按需加入 `market:read`；账户只读另需 `trading:read` 和对应账户的只读 grant。服务启动时验证发现目录里的唯一写工具为 `chart_alerts_update_review`。令牌及连接文件保存在私有目录；在凭据到期前轮换。
3. Ubuntu 主机准备项目依赖中的 Python MCP SDK、bubblewrap 和支持 `exec --json`、`exec resume` 的 Codex。为观察专设 Codex home，接入已有模型身份和模型路由。脚本仅加载模型路由，把 Codex 限制在只读沙箱内；外层文件系统隔离仅暴露运行库、专用 Codex home 和只读工作目录。MCP 令牌放在两者之外。
4. 在 `~/.config/market-watch/observer.env` 设置 PATH（包含对应 Python 和 codex）、OBSERVER_SCRIPT（本仓库 scripts/alert_observer.py 的绝对路径）、MW_INSTANCE、MW_CONNECTION、MW_OBSERVER_STATE 和 MW_OBSERVER_CODEX_HOME。每个实例只使用一份独立状态目录和一个运行入口。把同目录下的 mcp_connection.py、oms_morning.py 与观察脚本一起安装。
5. 安装仓库 deploy/ubuntu/market-watch-observer.{service,timer} 到 `~/.config/systemd/user/`，然后运行以下命令。

```sh
systemctl --user daemon-reload
systemctl --user enable --now market-watch-observer.timer
systemctl --user start market-watch-observer.service
journalctl --user -u market-watch-observer.service -n 10
# 停止轮询与正在运行的一次处理
systemctl --user stop market-watch-observer.timer market-watch-observer.service
```

默认每轮结束后约 30 秒再轮询，空队列不调用模型。观察有效期取信号发生后 15 分钟和规则到期时间中的较早值；可通过 `--max-age-seconds` 调整。超期仅记结果。接手后中断时，按会话与事件标记查找已完成的那一轮；查不到则记「待核对」，不会自动再次唤醒。同一实例并行启动会被本机文件锁跳过。凭据错误或后台不可达时保留数据库状态。

在安装主机用以下方式追问（会话 ID 来自告警触发详情，或专用状态目录本周的 .session 文件）。

```sh
CODEX_HOME="$HOME/.local/share/market-watch-observer/codex" codex resume <会话ID>
```

查看特定事件可用 `chart_alerts_events(event_id=...)`。若需筛选待处理项，传 `review_status="pending"`。手机实收以同事件的 `device_received_at` 为准。
