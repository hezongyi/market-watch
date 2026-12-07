# 阶段收口：日历续期、提醒及 PR/CI（2026-12-07）

用户本轮明确授权恢复集中提交、更新 PR 和运行 CI；之前阶段“暂不提交/PR/CI”仅描述其历史。
仍不自动合并、不打正式tag、不部署生产、不做真实账户交易。风险分类F1：重要后台执行与通知链路；
无新schema或迁移，复用已有隔离PG迁移/兼容验证、Ubuntu开发验收和独立Spec/Standards review。

## 日历与提醒

03:09Z重新取得 OANDA SG 常规、假日及支持页面，均HTTP200；见 `sources.json`，原文摘录在
`hours.txt`、`holidays.txt`、`help.txt`。EURUSD/USDCAD普通FX、黄金单独时段未变；假日页没有
列出本窗口特殊项，不代表未来完整假日覆盖。仅三品种有限窗续为
`[2026-12-07T00:00Z, 2026-12-14T00:00Z)`，修订
`oanda-sg-reviewed-20261207-through-20261214`。其他profile、scope、供源、规则和价格不变。

下次提醒时间为新加坡 **12月13日08:00**，过期为 **12月14日08:00**。
通知worker已有15秒健康扫描检查三品种精确来源与账号scope，同窗合并、每阶段一次；
持久通知ID避免重启重复，续期后旧提醒失效，投递前再次核对。复用Notification/Outbox，
沿用通知开关、安静时段和重试，不代用户确认、不自动续期、不批准或执行交易。
没有发送真实提醒测试；隔离Mock transport验证了投递一次及旧提醒抑制，不能宣称手机实收。
实际配置通知已启用、topic已配置，健康扫描与delivery心跳正常，见 `reminder-runtime.json`。

## 开发部署与回退

Ubuntu本机Docker `mw-dev`，入口 <https://quant.kookvv.com:8443/m/>。
通过mw-docker构建本任务候选，仅notification-worker换镜像：
`sha256:857f7f240b0c89fa1dd53cd33195744877d0ec85b3a59b73a77d403ff4f275b7`。
api/trading/data/market仅重建以加载日历，原镜像保留；migrate仅同步env，不运行迁移。
Web/TLS/ntfy容器身份不变；`containers-before.json`、`containers-after.json`保存精确状态。
已核对实际安装包3个提醒模块hash，见 `installed-notification-hashes.json`。

私有launcher：`/home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。
私有回退：`/tmp/mw-mt4-stage-close-20261207-private/run.before.json`。
回退只提取notification-worker旧image及本轮三项profile，不能整份覆盖后续配置。
旧profile在12/8 SG08:00后会过期，回退不代表来源日历仍有效。

启动或应用对应候选：

```bash
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps notification-worker
```

停止仅该后台服务使用同一命令前缀加 `stop notification-worker`；通知投递/健康提醒随之停止。
日历配置应用才定向重建api、trading-worker、data-worker、market-runtime、notification-worker。
不停止其他project，不清volume或持久journal。

## 检查

提醒与通知/日历定向检查43 passed（含独立PG及Mock投递），安装wheel交易/提醒/通知/日历
合并检查 **157 passed / 33.51s**；3项既有Alembic弃用提示。不是仅源挂载测试。
全部26个新增/变更Python文件Ruff通过，diff检查通过，金额精确显示边界检查通过。
金额回归已补入现有CI，完整Web构建/浏览器、Android、Compose及后端套件交由本次PR CI运行。
两项独立定向复核无新增P1/P2。真实Demo完整计划和隔离丢回报证据见上阶段，不重复下单。

开发交易账户仍禁用、EA交易许可关闭，14计划归档、38指令成功、0订单，bridge/EA/broker在线。
Android真机、新全库恢复、原H4根部语义仍按用户要求暂缓。

PR/CI精确提交及结果在实际运行完成后记录；不得用旧提交绿灯代替本次候选。
