import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


def mysql_query_count(sql: str, cfg) -> int:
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
    return int((proc.stdout.strip() or "0").splitlines()[0])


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


def main() -> None:
    parser = argparse.ArgumentParser(description="TTL cleanup for high-frequency snapshot tables.")
    parser.add_argument("--ttl-days", type=int, default=30, help="Delete rows older than N days")
    parser.add_argument("--dry-run", action="store_true", help="Report rows to delete without deleting")
    args = parser.parse_args()

    cfg = load_config()
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.ttl_days)
    cutoff_str = cutoff.strftime("%Y-%m-%d %H:%M:%S")

    targets = [
        ("orderbook_snapshots", "ts"),
        ("quotes", "ts"),
    ]

    started = time.perf_counter()
    result: dict[str, object] = {
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "ttl_days": args.ttl_days,
        "cutoff_utc": cutoff_str,
        "dry_run": args.dry_run,
        "tables": {},
    }

    for table, ts_col in targets:
        count_sql = f"SELECT COUNT(*) FROM {table} WHERE {ts_col} < '{cutoff_str}';"
        to_delete = mysql_query_count(count_sql, cfg)
        deleted = 0
        if not args.dry_run and to_delete > 0:
            delete_sql = f"DELETE FROM {table} WHERE {ts_col} < '{cutoff_str}';"
            mysql_exec(delete_sql, cfg)
            deleted = to_delete
        result["tables"][table] = {
            "to_delete": to_delete,
            "deleted": deleted,
        }

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    result["elapsed_ms"] = elapsed_ms
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
