import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


def _sql_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _mysql_query_one(sql: str, cfg) -> str:
    env = os.environ.copy()
    env["MYSQL_PWD"] = cfg.mysql_password
    cmd = [
        "mysql",
        "-N",
        "-B",
        "-h",
        cfg.mysql_host,
        "-P",
        str(cfg.mysql_port),
        "-u",
        cfg.mysql_user,
        cfg.mysql_database,
        "-e",
        sql,
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True, env=env)
    return (proc.stdout.strip().splitlines() or [""])[0]


def _mysql_exec(sql: str, cfg) -> None:
    env = os.environ.copy()
    env["MYSQL_PWD"] = cfg.mysql_password
    cmd = [
        "mysql",
        "-h",
        cfg.mysql_host,
        "-P",
        str(cfg.mysql_port),
        "-u",
        cfg.mysql_user,
        cfg.mysql_database,
        "-e",
        sql,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, env=env)


def _load_state(path: Path, cfg, state_key: str) -> dict:
    try:
        raw = _mysql_query_one(
            "SELECT JSON_EXTRACT(state_value, '$') FROM app_kv_state "
            f"WHERE state_key='{_sql_escape(state_key)}' LIMIT 1;",
            cfg,
        )
        if raw:
            return json.loads(raw)
    except Exception:
        pass
    if not path.exists():
        return {"consecutive_failures": 0, "last_alert_at": 0, "last_error": ""}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"consecutive_failures": 0, "last_alert_at": 0, "last_error": ""}


def _save_state(path: Path, state: dict, cfg, state_key: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=True), encoding="utf-8")
    _mysql_exec(
        "INSERT INTO app_kv_state (state_key, state_value) VALUES "
        f"('{_sql_escape(state_key)}', CAST('{_sql_escape(json.dumps(state, ensure_ascii=True))}' AS JSON)) "
        "ON DUPLICATE KEY UPDATE state_value = VALUES(state_value);",
        cfg,
    )


def _notify(message: str, webhook_url: str, tg_token: str, tg_chat_id: str) -> None:
    cmd = ["python3.12", "scripts/alert_notifier.py", "--message", message]
    if webhook_url:
        cmd.extend(["--webhook-url", webhook_url])
    elif tg_token and tg_chat_id:
        cmd.extend(["--telegram-bot-token", tg_token, "--telegram-chat-id", tg_chat_id])
    else:
        return
    subprocess.run(cmd, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one ingest command with failure alerts.")
    parser.add_argument(
        "--command",
        default="python3.12 scripts/run_ingest_once.py --limit 10",
        help="Ingest command to execute",
    )
    parser.add_argument("--fail-threshold", type=int, default=5)
    parser.add_argument("--alert-cooldown-seconds", type=int, default=900)
    parser.add_argument("--state-file", default="data/ingest_alert_state.json")
    parser.add_argument("--state-key", default="ingest_alert_state")
    parser.add_argument("--webhook-url", default=os.getenv("ALERT_WEBHOOK_URL", ""))
    parser.add_argument("--telegram-bot-token", default=os.getenv("TELEGRAM_BOT_TOKEN", ""))
    parser.add_argument("--telegram-chat-id", default=os.getenv("TELEGRAM_CHAT_ID", ""))
    args = parser.parse_args()

    cfg = load_config()
    state_path = Path(args.state_file)
    state = _load_state(state_path, cfg, args.state_key)

    proc = subprocess.run(args.command, shell=True, capture_output=True, text=True)
    ok = proc.returncode == 0
    now = int(time.time())

    if ok:
        if state.get("consecutive_failures", 0) >= args.fail_threshold:
            _notify(
                "[RECOVERED] ingest command recovered after failures",
                args.webhook_url,
                args.telegram_bot_token,
                args.telegram_chat_id,
            )
        state["consecutive_failures"] = 0
        state["last_error"] = ""
    else:
        state["consecutive_failures"] = int(state.get("consecutive_failures", 0)) + 1
        state["last_error"] = (proc.stderr or proc.stdout or "").strip()[:500]
        should_alert = state["consecutive_failures"] >= args.fail_threshold and (
            now - int(state.get("last_alert_at", 0)) >= args.alert_cooldown_seconds
        )
        if should_alert:
            _notify(
                f"[ALERT] ingest failed {state['consecutive_failures']} times. last_error={state['last_error']}",
                args.webhook_url,
                args.telegram_bot_token,
                args.telegram_chat_id,
            )
            state["last_alert_at"] = now

    _save_state(state_path, state, cfg, args.state_key)
    print(
        json.dumps(
            {
                "ok": ok,
                "returncode": proc.returncode,
                "consecutive_failures": state["consecutive_failures"],
                "last_error": state["last_error"],
            },
            ensure_ascii=True,
        )
    )
    if not ok:
        raise SystemExit(proc.returncode)


if __name__ == "__main__":
    main()
