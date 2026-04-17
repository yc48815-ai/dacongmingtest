import argparse
import csv
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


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


def upsert_event(event_external_id: str, name: str, start_time: str | None, sport: str | None, raw_json: str, cfg) -> int:
    start_time_sql = "NULL"
    if start_time and len(start_time) >= 19:
        start_time_sql = f"'{sql_escape(start_time[:19].replace('T', ' '))}'"
    sport_sql = "NULL" if not sport else f"'{sql_escape(sport[:64])}'"

    sql = (
        "INSERT INTO events (external_id, source, name, start_time, sport, raw_json) VALUES "
        f"('{sql_escape(event_external_id)}', 'pinnacle', '{sql_escape(name[:255])}', {start_time_sql}, {sport_sql}, '{sql_escape(raw_json)}') "
        "ON DUPLICATE KEY UPDATE name=VALUES(name), start_time=VALUES(start_time), sport=VALUES(sport), raw_json=VALUES(raw_json);"
    )
    mysql_exec(sql, cfg)
    event_id = mysql_query_one(
        "SELECT id FROM events "
        f"WHERE source='pinnacle' AND external_id='{sql_escape(event_external_id)}' LIMIT 1;",
        cfg,
    )
    return int(event_id)


def upsert_market(market_external_id: str, event_id: int, question: str, rules_text: str, raw_json: str, cfg) -> None:
    sql = (
        "INSERT INTO markets (external_id, event_id, source, question, rules_text, raw_json) VALUES "
        f"('{sql_escape(market_external_id)}', {event_id}, 'pinnacle', '{sql_escape(question[:512])}', '{sql_escape(rules_text)}', '{sql_escape(raw_json)}') "
        "ON DUPLICATE KEY UPDATE event_id=VALUES(event_id), question=VALUES(question), rules_text=VALUES(rules_text), raw_json=VALUES(raw_json);"
    )
    mysql_exec(sql, cfg)


def upsert_quote(market_external_id: str, ts: str | None, best_bid: str | None, best_ask: str | None, cfg) -> None:
    market_id = mysql_query_one(
        "SELECT id FROM markets "
        f"WHERE source='pinnacle' AND external_id='{sql_escape(market_external_id)}' LIMIT 1;",
        cfg,
    )
    if not market_id:
        return
    ts_sql = "UTC_TIMESTAMP(3)"
    if ts and len(ts) >= 19:
        ts_sql = f"'{sql_escape(ts[:19].replace('T', ' '))}'"
    bid_sql = "NULL" if not best_bid else str(float(best_bid))
    ask_sql = "NULL" if not best_ask else str(float(best_ask))
    mid_sql = "NULL"
    if best_bid and best_ask:
        mid_sql = str((float(best_bid) + float(best_ask)) / 2.0)
    sql = (
        "INSERT INTO quotes (market_id, ts, best_bid, best_ask, mid) VALUES "
        f"({int(market_id)}, {ts_sql}, {bid_sql}, {ask_sql}, {mid_sql});"
    )
    mysql_exec(sql, cfg)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import Pinnacle CSV into events/markets/quotes. Expected columns: "
        "event_id,event_name,start_time,sport,market_id,question,rules_text,best_bid,best_ask,ts"
    )
    parser.add_argument("--csv", required=True, help="Path to CSV file")
    args = parser.parse_args()

    cfg = load_config()
    csv_path = Path(args.csv)
    inserted_rows = 0

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            event_external_id = row.get("event_id", "").strip()
            market_external_id = row.get("market_id", "").strip()
            if not event_external_id or not market_external_id:
                continue
            raw_json = json.dumps(row, ensure_ascii=True)
            event_id = upsert_event(
                event_external_id=event_external_id,
                name=row.get("event_name", event_external_id).strip() or event_external_id,
                start_time=(row.get("start_time") or "").strip() or None,
                sport=(row.get("sport") or "").strip() or None,
                raw_json=raw_json,
                cfg=cfg,
            )
            upsert_market(
                market_external_id=market_external_id,
                event_id=event_id,
                question=(row.get("question") or row.get("market_name") or market_external_id).strip(),
                rules_text=(row.get("rules_text") or "").strip(),
                raw_json=raw_json,
                cfg=cfg,
            )
            upsert_quote(
                market_external_id=market_external_id,
                ts=(row.get("ts") or "").strip() or None,
                best_bid=(row.get("best_bid") or "").strip() or None,
                best_ask=(row.get("best_ask") or "").strip() or None,
                cfg=cfg,
            )
            inserted_rows += 1

    print(json.dumps({"csv": str(csv_path), "processed_rows": inserted_rows}, ensure_ascii=True))


if __name__ == "__main__":
    main()
