import json
import os
import subprocess
import sys
import time
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config
from src.ingest.apisports_client import ApiSportsClient, ApiSportsConfig, normalize_apisports_item


def sql_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def mysql_exec(sql: str, cfg) -> None:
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
    subprocess.run(cmd, check=True, env=env, capture_output=True, text=True)


def mysql_query_one(sql: str, cfg) -> str:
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
    proc = subprocess.run(cmd, check=True, env=env, capture_output=True, text=True)
    return (proc.stdout.strip().splitlines() or [""])[0]


def upsert_event(item: dict, cfg) -> int:
    start_sql = "NULL"
    if item["start_time"]:
        start_sql = f"'{sql_escape(item['start_time'])}'"
    sql = (
        "INSERT INTO events (external_id, source, name, start_time, sport, raw_json) VALUES "
        f"('{sql_escape(item['event_external_id'])}', 'api_sports', '{sql_escape(item['event_name'][:255])}', {start_sql}, "
        f"'{sql_escape(item['sport'][:64])}', '{sql_escape(item['raw_json'])}') "
        "ON DUPLICATE KEY UPDATE name=VALUES(name), start_time=VALUES(start_time), sport=VALUES(sport), raw_json=VALUES(raw_json);"
    )
    mysql_exec(sql, cfg)
    event_id = mysql_query_one(
        "SELECT id FROM events "
        f"WHERE source='api_sports' AND external_id='{sql_escape(item['event_external_id'])}' LIMIT 1;",
        cfg,
    )
    return int(event_id)


def upsert_market(item: dict, event_id: int, cfg) -> int:
    sql = (
        "INSERT INTO markets (external_id, event_id, source, question, rules_text, raw_json) VALUES "
        f"('{sql_escape(item['market_external_id'])}', {event_id}, 'api_sports', '{sql_escape(item['question'][:512])}', "
        f"'{sql_escape(item['rules_text'])}', '{sql_escape(item['raw_json'])}') "
        "ON DUPLICATE KEY UPDATE event_id=VALUES(event_id), question=VALUES(question), rules_text=VALUES(rules_text), raw_json=VALUES(raw_json);"
    )
    mysql_exec(sql, cfg)
    market_id = mysql_query_one(
        "SELECT id FROM markets "
        f"WHERE source='api_sports' AND external_id='{sql_escape(item['market_external_id'])}' LIMIT 1;",
        cfg,
    )
    return int(market_id)


def insert_quote(market_id: int, best_bid: float | None, best_ask: float | None, cfg) -> None:
    bid_sql = "NULL" if best_bid is None else str(best_bid)
    ask_sql = "NULL" if best_ask is None else str(best_ask)
    mid_sql = "NULL"
    if best_bid is not None and best_ask is not None:
        mid_sql = str((best_bid + best_ask) / 2.0)
    sql = (
        "INSERT INTO quotes (market_id, ts, best_bid, best_ask, mid) VALUES "
        f"({market_id}, UTC_TIMESTAMP(3), {bid_sql}, {ask_sql}, {mid_sql});"
    )
    mysql_exec(sql, cfg)


def _load_rate_state(path: Path, cfg, state_key: str) -> dict:
    try:
        raw = mysql_query_one(
            "SELECT JSON_EXTRACT(state_value, '$') FROM app_kv_state "
            f"WHERE state_key = '{sql_escape(state_key)}' LIMIT 1;",
            cfg,
        )
        if raw:
            return json.loads(raw)
    except Exception:
        pass
    if not path.exists():
        return {"requests": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"requests": []}


def _save_rate_state(path: Path, state: dict, cfg, state_key: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=True), encoding="utf-8")
    mysql_exec(
        "INSERT INTO app_kv_state (state_key, state_value) VALUES "
        f"('{sql_escape(state_key)}', CAST('{sql_escape(json.dumps(state, ensure_ascii=True))}' AS JSON)) "
        "ON DUPLICATE KEY UPDATE state_value = VALUES(state_value);",
        cfg,
    )


def enforce_rate_limits(
    *,
    state_path: Path,
    cfg,
    state_key: str,
    per_day_limit: int,
    per_minute_limit: int,
) -> None:
    now = int(time.time())
    state = _load_rate_state(state_path, cfg, state_key)
    requests = [int(ts) for ts in state.get("requests", []) if isinstance(ts, int) or str(ts).isdigit()]

    # Keep only last 24h for day-level accounting.
    day_window_start = now - 86400
    requests = [ts for ts in requests if ts >= day_window_start]

    minute_count = sum(1 for ts in requests if ts >= now - 60)
    day_count = len(requests)

    if day_count >= per_day_limit:
        raise RuntimeError(
            f"API-Sports local day limit reached: {day_count}/{per_day_limit}. "
            "Wait until rolling 24h window moves forward."
        )
    if minute_count >= per_minute_limit:
        raise RuntimeError(
            f"API-Sports local minute limit reached: {minute_count}/{per_minute_limit}. "
            "Please wait a bit before next run."
        )

    requests.append(now)
    _save_rate_state(
        state_path,
        {"requests": requests, "updated_at_utc": datetime.now(timezone.utc).isoformat()},
        cfg,
        state_key,
    )


def main() -> None:
    cfg = load_config()
    api_cfg = ApiSportsConfig(
        api_base=os.getenv("API_SPORTS_API_BASE", "https://v1.football.api-sports.io"),
        api_key=os.getenv("API_SPORTS_KEY", ""),
        bookmaker_name=os.getenv("API_SPORTS_BOOKMAKER", "Pinnacle"),
        bookmaker_id=(os.getenv("API_SPORTS_BOOKMAKER_ID") or "").strip() or None,
        sport=os.getenv("API_SPORTS_SPORT", "football"),
        league=os.getenv("API_SPORTS_LEAGUE") or None,
        season=os.getenv("API_SPORTS_SEASON") or None,
        date=os.getenv("API_SPORTS_DATE") or None,
        timeout_seconds=cfg.probe_timeout_seconds,
    )
    if not api_cfg.api_key:
        print(json.dumps({"error": "missing API_SPORTS_KEY"}, ensure_ascii=True))
        raise SystemExit(1)

    # Local guard to avoid hitting free-tier limits.
    per_day_limit = int(os.getenv("API_SPORTS_MAX_PER_DAY", "100"))
    per_minute_limit = int(os.getenv("API_SPORTS_MAX_PER_MINUTE", "10"))
    rate_state_path = Path(os.getenv("API_SPORTS_RATE_STATE_FILE", "data/apisports_rate_state.json"))
    rate_state_key = os.getenv("API_SPORTS_RATE_STATE_KEY", "apisports_rate_state")
    try:
        enforce_rate_limits(
            state_path=rate_state_path,
            cfg=cfg,
            state_key=rate_state_key,
            per_day_limit=per_day_limit,
            per_minute_limit=per_minute_limit,
        )
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        raise SystemExit(1)

    client = ApiSportsClient(api_cfg)
    try:
        raw_items = client.fetch_odds()
    except urllib.error.HTTPError as exc:
        print(json.dumps({"error": f"HTTPError: {exc.code}"}, ensure_ascii=True))
        raise SystemExit(1)
    except urllib.error.URLError as exc:
        print(json.dumps({"error": f"URLError: {exc.reason}"}, ensure_ascii=True))
        raise SystemExit(1)

    processed = 0
    skipped = 0
    for raw in raw_items:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        normalized = normalize_apisports_item(
            raw,
            api_cfg.bookmaker_name,
            api_cfg.bookmaker_id,
        )
        if normalized is None:
            skipped += 1
            continue
        event_id = upsert_event(normalized, cfg)
        market_id = upsert_market(normalized, event_id, cfg)
        insert_quote(market_id, normalized["best_bid"], normalized["best_ask"], cfg)
        processed += 1

    print(
        json.dumps(
            {
                "source": "api_sports",
                "raw_items": len(raw_items),
                "processed": processed,
                "skipped": skipped,
                "bookmaker": api_cfg.bookmaker_name,
                "bookmaker_id": api_cfg.bookmaker_id,
                "local_rate_limits": {
                    "per_day": per_day_limit,
                    "per_minute": per_minute_limit,
                    "state_file": str(rate_state_path),
                    "state_key": rate_state_key,
                },
            },
            ensure_ascii=True,
        )
    )


if __name__ == "__main__":
    main()
