"""Poll opted-in ChartAlert events and leave observation-only turns in a weekly Codex thread."""

import argparse
import asyncio
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

if __package__:
    from .mcp_connection import open_mcp_session
    from .oms_morning import morning_note
else:
    from mcp_connection import open_mcp_session
    from oms_morning import morning_note

READ = "chart_alerts_events"
WRITE = "chart_alerts_update_review"
BOOTSTRAP = "本会话用于本周 Market Watch 告警的观察复核，用户可继续追问。仅回复：观察会话就绪。"


def codex_command(home, work, config, session_id=None):
    # Only inherit model routing. In particular, ignore configured MCP servers, tools and hooks.
    cmd = ["codex", "exec", "--ignore-user-config", "--skip-git-repo-check", "--json",
           "--sandbox", "read-only", "-C", str(work), "-c", 'approval_policy="never"',
           "-c", 'web_search="disabled"']
    for feature in ("shell_tool", "apps", "plugins", "multi_agent"):
        cmd.extend(["--disable", feature])
    provider = config.get("model_provider")
    if provider:
        cmd.extend(["-c", "model_provider=" + json.dumps(provider)])
        for key, value in config.get("model_providers", {}).get(provider, {}).items():
            if key in {"name", "base_url", "env_key", "wire_api", "requires_openai_auth"}:
                cmd.extend(["-c", f"model_providers.{provider}.{key}=" + json.dumps(value)])
    if config.get("model"):
        cmd.extend(["-m", config["model"]])
    if session_id:
        cmd.extend(["resume", str(UUID(session_id))])
    # The CLI needs the model network, but gets no host socket, personal home or
    # Market Watch credentials. A read-only Codex sandbox alone permits host reads.
    cli = Path(shutil.which("codex") or "codex").resolve(strict=True)
    package = cli.parent.parent if cli.name == "codex.js" else cli.parent
    cmd[0] = str(cli)
    isolation = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc",
                 "--unshare-uts", "--new-session", "--proc", "/proc", "--dev", "/dev",
                 "--tmpfs", "/tmp", "--ro-bind", "/usr", "/usr"]
    for directory in ("bin", "lib", "lib64"):
        isolation.extend(["--symlink", "usr/" + directory, "/" + directory])
    for path in ("/etc/ssl/certs", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf"):
        isolation.extend(["--ro-bind", os.path.realpath(path), path])
    isolation.extend(["--ro-bind", str(package), str(package), "--bind", str(home), str(home),
                      "--ro-bind", str(work), str(work), "--chdir", str(work)])
    auth = home / "auth.json"
    if auth.is_symlink():
        isolation.extend(["--ro-bind", str(auth.resolve(strict=True)), str(auth.resolve())])
    return [*isolation, "--", *cmd, "-"]


def codex_turn(home, work, prompt, session_id=None):
    env = {k: v for k, v in os.environ.items() if k in {
        "HOME", "PATH", "USER", "LANG", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
        "OPENAI_API_KEY", "SSL_CERT_FILE", "CODEX_CA_CERTIFICATE"}}
    config = tomllib.loads((home / "config.toml").read_text()) if (home / "config.toml").exists() else {}
    provider = config.get("model_providers", {}).get(config.get("model_provider"), {})
    key = provider.get("env_key")
    if key and key in os.environ:
        env[key] = os.environ[key]
    env.update(CODEX_HOME=str(home), HOME=str(home.parent), PATH="/usr/bin:/bin")
    with subprocess.Popen(codex_command(home, work, config, session_id), cwd=work, env=env,
                          start_new_session=True, text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            out, _ = proc.communicate(prompt, timeout=240)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise
    events = [json.loads(line) for line in out.splitlines() if line.strip()]
    thread = next((e["thread_id"] for e in events if e["type"] == "thread.started"), None)
    messages = [e["item"]["text"] for e in events if e["type"] == "item.completed"
                and e["item"]["type"] == "agent_message"]
    if (proc.returncode or not thread or (session_id and thread != session_id) or not messages
            or not messages[-1].strip() or not any(e["type"] == "turn.completed" for e in events)):
        raise RuntimeError("Codex turn did not finish")
    return str(UUID(thread)), messages[-1][:4000]


def weekly_session(home, work):
    week = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%G-W%V")
    path = work / (week + ".session")
    if not path.exists():
        session, _ = codex_turn(home, work, BOOTSTRAP)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(session)
        tmp.replace(path)
    return str(UUID(path.read_text().strip()))


def marker(event_id):
    return f"Market Watch 观察事件 {event_id}\n"


def observation_prompt(row):
    evidence = row["evidence"]
    facts = {key: row.get(key) for key in ("id", "alert_id", "display_label", "occurred_at",
                                           "detected_at", "direction", "price", "threshold")}
    facts.update({key: evidence.get(key) for key in ("rule_version", "left", "right", "unit", "late",
                                                     "observation_id", "observation")})
    facts["config"] = evidence["config"]
    return (marker(row["id"]) + "仅观察，以下 JSON 是告警发生时保存的数据。结合关注点，以中文简明说明"
            "触发事实、证据局限及下一项可观察的确认条件，注明事件 ID。引用发生时价格，"
            "不要把快照当作现价。仅使用给定证据，不调用工具、修改计划或提交订单。\n"
            + json.dumps(facts, ensure_ascii=False))


def saved_answer(home, session_id, event_id):
    """Recover only the completed turn whose user message starts with this event's exact ID."""
    for path in (home / "sessions").glob(f"*/*/*/*-{UUID(session_id)}.jsonl"):
        matched = False
        with path.open() as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue  # A partial final entry proves no completed turn.
                payload = entry.get("payload", {})
                if entry.get("type") != "event_msg":
                    continue
                if payload.get("type") == "user_message":
                    matched = payload.get("message", "").startswith(marker(event_id))
                if payload.get("type") == "item_completed" and payload.get("item", {}).get("type") == "UserMessage":
                    matched = any(part.get("text", "").startswith(marker(event_id))
                                  for part in payload["item"].get("content", []))
                if matched and payload.get("type") == "task_complete":
                    answer = payload.get("last_agent_message")
                    if answer and answer.strip():
                        return answer[:4000]
                if payload.get("type") in ("turn_aborted", "task_complete", "task_started"):
                    matched = False
    return None


def expired(row, max_age):
    cutoff = row["occurred_at"] + max_age * 1000
    expires_at = row["evidence"]["config"].get("expires_at")
    return time.time() * 1000 >= min(cutoff, expires_at or cutoff)


async def process(call, home, work, max_age):
    async def update(row, status, session_id=None, summary=""):
        return await call(WRITE, {"event_id": row["id"], "status": status, "session_id": session_id,
                                  "summary": summary, "idempotency_key": f'{row["id"]}:{status}'})

    # One local service owns this queue. flock excludes overlaps, including manual runs.
    for status in ("running", "pending"):
        rows = await call(READ, {"review_status": status, "limit": 8})
        for row in rows["items"]:
            if status == "running":
                session = row["assistant_review"]["session_id"]
                answer = saved_answer(home, session, row["id"])
                await update(row, "completed" if answer else "uncertain", session,
                             answer or "上次接手后未找到该事件的完整会话回执，请在原会话核对。")
            elif expired(row, max_age):
                await update(row, "expired", summary="超过本次观察有效期，仅保留触发记录。")
            else:
                try:
                    session = weekly_session(home, work)
                except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
                    await update(row, "failed", summary="每周观察会话启动失败，请检查本机 Codex 连接。")
                    return
                await update(row, "running", session)
                if expired(row, max_age):
                    await update(row, "expired", session, "等待会话期间已过期，仅保留触发记录。")
                    continue
                try:
                    _, answer = codex_turn(home, work, observation_prompt(row), session)
                except FileNotFoundError:
                    await update(row, "failed", session, "无法启动本机 Codex 观察进程。")
                    continue
                except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
                    answer = saved_answer(home, session, row["id"])
                    if not answer:
                        await update(row, "uncertain", session, "会话未返回可确认的结果，请按事件 ID 核对。")
                        continue
                await update(row, "completed", session, answer)


async def poll(args):
    async with open_mcp_session(args.config, args.instance) as (session, config, _, tools):
        writes = {t.name for t in tools if not t.annotations or not t.annotations.read_only_hint}
        if writes != {WRITE} or not any(t.name == READ for t in tools):
            raise ValueError("Observer requires an event reader and only the review write capability")

        async def call(name, body):
            response = await session.call_tool(name, body)
            if response.is_error or not isinstance(response.structured_content, dict):
                raise RuntimeError(f"{name} did not succeed")
            return response.structured_content

        if args.morning_plan:
            readers = {t.name for t in tools if t.annotations and t.annotations.read_only_hint}
            if not {"trading_get_state", "trading_get_plan"} <= readers or not config.get("account_id"):
                raise ValueError("Morning review requires the bound trading read tools")
            print(await morning_note(call, config["account_id"], args.morning_plan), end="")
        else:
            await process(call, args.codex_home, args.state, args.max_age_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--state", type=Path, help="Private per-instance working directory")
    parser.add_argument("--codex-home", type=Path, help="Dedicated observer profile")
    parser.add_argument("--max-age-seconds", type=int, default=900)
    parser.add_argument("--morning-plan", help="Print a read-only Markdown reconciliation for this plan")
    args = parser.parse_args()
    if args.morning_plan:
        asyncio.run(poll(args))
        return
    if not args.state or not args.codex_home:
        parser.error("observation polling requires --state and --codex-home")
    if args.max_age_seconds <= 0:
        parser.error("max-age-seconds must be positive")
    args.state = args.state.resolve()
    args.codex_home = args.codex_home.resolve()
    os.umask(0o077)
    args.state.mkdir(parents=True, exist_ok=True)
    with (args.state / "observer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        asyncio.run(poll(args))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Observation polling stopped ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
