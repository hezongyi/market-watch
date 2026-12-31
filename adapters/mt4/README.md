# Separate MT4 demo and live bridges

Use one portable MT4 installation, terminal ID, Windows task, bridge token and pair of execution journals
per broker account. Each installation runs only its own Market Watch EA. Leave the source terminal intact.
Existing demo bindings retain their account ID and credentials. USD and CHF are supported.

For end-to-end setup and permission checks for a newly added account, follow
[MT4 account onboarding](ACCOUNT-ONBOARDING.md). It covers binding, isolated bridge setup,
snapshot verification and the independent terminal, EA and backend execution switches.

Use `python -m alerts.trading.admin bind-demo` or `bind-live` with `--identity-file <private.json>
--token-output <new-private.json>` to pair the exact broker, server, login, currency, environment and terminal ID.
Binding creates a mobile grant and starts with backend execution disabled. For MCP use
`grant --agent-id <agent> --account-id <id> --write` for each authorized account. Keep tokens on trusted hosts.

Match BoundEnvironment, BoundBroker, BoundServer, BoundCurrency, TerminalId and BoundDemoLogin or BoundLiveLogin
to the terminal. PermitDemoTrades and PermitLiveTrades default false. Enable only the matching EA permission
in the isolated terminal. Check the broker connection and fresh snapshot before changing the independent backend
switch in the phone. Closing execution stops managed plans and rejects unsent commands. In-flight commands
can still settle; existing broker orders and protections remain. Reopening does not restart stopped plans.
After restarting either bridge, check its identity, outstanding results, journal and advancing snapshot sequence.

The file/order model is adapted from DWX Connect fixed at
`ca43c7ba5c0a4dcc5d7906e68f64f5e5be56b142`; retain `ea/LICENSE.dwx` when distributing.
The original wrapping integer command queue/reset is not exposed. UUID journals in
`MQL4/Files/MWBridge` survive restarts and must not be removed to retry a command.

Install Python **3.13.17** and `websockets==17.1` in the isolated Windows environment.
The checked-in `agent/run.ps1` refuses any other Python version before starting the agent.
Each account must have its own copied runtime directory, terminal installation, private
configuration and journal. Do not share a venv or interpreter between demo and live.
Copy this directory with its parent `adapters` layout, compile the EA in that separate terminal's
MetaEditor, set the exact environment-specific binding above and attach once.
Begin with PermitDemoTrades=false and verify continuous account, orders, history, contract
and Bid/Ask identity through Linux and the phone. Compilation alone does not establish actual broker execution.

Private agent JSON fields: `url` (verified wss bridge path including account ID), `token`,
`identity` (exact bound broker/server/login/environment=demo-or-live/currency=USD-or-CHF/terminal_id),
`terminal_files` (absolute isolated MQL4/Files/MWBridge directory), `journal_path` (private SQLite).
Do not commit this JSON. Restrict its Windows ACL to the operator/service user.

From the copied package root:

```powershell
python -m adapters.mt4.agent.agent --config C:\private\mw-demo-bridge.json
```

Stop with Ctrl+C; query Linux `/api/trading/state` for status. No Windows inbound port is
needed. To run on login, a Windows scheduled task may invoke that same command with exact
Python path and working directory; do not configure automatic startup on an unverified
terminal. Status and diagnoses must redact token and account number.

For a manually started Windows task, use `agent/run.ps1 -Python <runtime-python.exe> -Config
<private-config.json>` with no automatic trigger until verified. The wrapper waits for Python
and redirects OS stdout/stderr handles directly. PowerShell5.1's native stderr redirection
with ErrorActionPreference=Stop can otherwise kill the bridge on its first retry warning.
The Python loop retries stale/missing EA snapshots and HTTP handshake failures (including
the backend's short busy fence) without changing command IDs or deleting journals.
Identity/protocol/ticket-precondition mismatches remain fatal and require investigation.

When a scheduled task is approved, configure failure recovery with a one-minute restart
interval and a high retry limit such as 999. Keep `MultipleInstances=IgnoreNew` so a
watchdog cannot create a second writer. Do not configure automatic startup on an unverified
terminal. Status and diagnoses must redact token and account number.

`Stop-ScheduledTask` can leave the Start-Process Python child running. Before restarting,
inspect Win32_Process and terminate only the Python venv redirector/interpreter whose
command line exactly identifies this module and private config and whose executable is
inside the isolated installation. Verify the old processes have exited, then start the
manual task and check that its state remains Running and backend sequence advances.
Never delete agent.lock or either execution journal to resolve ownership. A redirector
and its child interpreter are one executor; a second independent interpreter is not.

The task's `LastTaskResult` is not a bridge health signal by itself. Windows may report
`0x800710e0` when a watchdog requests a duplicate start and the task correctly ignores it
because it is already running. Treat the account as healthy only when the task is
`Running`, exactly one bridge executor owns the terminal, the snapshot sequence advances,
`complete=true`, `broker_online=true`, `ea_online=true` and `errors=[]`. A stopped task,
multiple executors or a stalled sequence requires `Diagnose` and a controlled `Restart`.

If the task stops after repeated failures, inspect Windows Event Viewer / WER for the
Python executable and `libssl-3.dll`, then verify the task action still points to this
account's 3.13.17 runtime and private config. Do not solve a crash by deleting journals,
changing the account token or starting a second interpreter.

The agent and EA write durable receipt/execute records before handoff/calls. They never
repeat an uncertain broker mutation. Unknown freezes the Linux account. A partial close
that changes ticket is deliberately unknown until an explicit broker relation is verified;
no comment matching or automatic position replacement is implemented.

The Python agent owns `agent.lock` for its lifetime (Windows byte lock / Linux flock).
Only one agent may write a terminal's lease or command file. Before handoff it verifies the
current ticket hash against the approved dispatch. The EA retains the highest generation in
`generation.txt` and checks a versioned TSV including cumulative USD risk and explicit SL-clear
policy. Backend checks broker-confirmed initial protection, actual price/quantity and filled
risk again. This source review and Linux synthetic testing do not establish MQL4 compatibility.

### GTC pending orders

EA 1.116 reports `pending_gtc_v1` and agent rolling-3 reports `file_pending_gtc_v1`.
Enable new GTC orders only after both appear on a fresh snapshot for this account.
Upgrade compatible readers first. Legacy timed orders, ticket operations and approved
market orders retain their original wire formats.

A GTC open or price-only modification uses 31 fields. The protocol name in field 0
ends in `-gtc`. Fields 27–30 (zero-based) carry the original open time (`-` on
open), pending type, literal `0` and `GTC`. Field 4 still limits the command lifetime.
The EA checks the pending side and distances before submission. A pending ticket
with zero broker expiration carries `gtc: true` in snapshots and receipts. Missing
expiration alone does not establish GTC. Immediate fills use position facts and
the originating command comment. An imposed expiry leaves the command unknown.
Reconcile the actual ticket before further action. Never replay the command or
disable the compatible reader while a GTC ticket or uncertain receipt remains.

Linux background management uses `python -m alerts.runtime --profile trading`; enable
`ALERTS_TRADING_RUNTIME_ENABLED=true` on API/notification monitors when deploying that service.
It reports actual loop progress as `trading_management`; a phone/notification process is not
required to execute an already approved plan. No account is created or enabled automatically.

CHF native balances, P&L, margin and tick values remain CHF. Approved risk budgets stay USD;
backend sizing/checks/receipts and EA checks use native loss / fresh broker USDCHF Bid.
Missing/stale conversion blocks opens and modifications; close/cancel do not require FX.
QuoteClock.mqh waits for newly observed ticks after startup; timer updates never refresh old
prices across market closure. Tick size uses SYMBOL_TRADE_TICK_SIZE in price units.

The checked-in `agent/control.ps1` now provides Start/Stop/Restart/Status/Diagnose,
including exact task/installation/module/config ownership checks and child termination.
`agent/diagnostics.py` reads local facts without taking the writer lock or exposing credentials.
See [preparation, native tests and Demo acceptance](ACCEPTANCE.md) for runnable controls,
read-only HTTPS preflight, full synthetic lifecycle and market-open evidence requirements.
