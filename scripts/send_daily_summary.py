import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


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
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True, env=env)
    return (proc.stdout.strip().splitlines() or ["0"])[0]


def send_message(message: str) -> None:
    cmd = ["python3.12", "scripts/alert_notifier.py", "--message", message]
    subprocess.run(cmd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Send daily paper-trading summary to Telegram/Webhook.")
    parser.add_argument("--date", default="", help="UTC date in YYYY-MM-DD, defaults to today UTC")
    parser.add_argument("--preview-only", action="store_true", help="Print message only, do not send")
    args = parser.parse_args()

    cfg = load_config()
    day = args.date.strip() or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    total_signals = int(
        mysql_query_one(
            f"""
SELECT COUNT(*)
FROM paper_trades
WHERE DATE(ts_open) = '{day}';
""".strip(),
            cfg,
        )
    )
    tradeable_count = int(
        mysql_query_one(
            f"""
SELECT COUNT(*)
FROM paper_trades
WHERE DATE(ts_open) = '{day}'
  AND is_tradeable = 1;
""".strip(),
            cfg,
        )
    )
    settlement_net = float(
        mysql_query_one(
            f"""
SELECT IFNULL(SUM(IFNULL(settlement_pnl,0)-IFNULL(fees,0)),0)
FROM paper_trades
WHERE DATE(ts_open) = '{day}';
""".strip(),
            cfg,
        )
    )
    settlement_count = int(
        mysql_query_one(
            f"""
SELECT COUNT(*)
FROM paper_trades
WHERE DATE(ts_open) = '{day}'
  AND settlement_pnl IS NOT NULL;
""".strip(),
            cfg,
        )
    )

    direction = "盈利" if settlement_net > 0 else ("亏损" if settlement_net < 0 else "持平")
    message = (
        "【每日纸面汇总】\n"
        f"- 日期(UTC): {day}\n"
        f"- 当天信号数: {total_signals}\n"
        f"- 可交易数: {tradeable_count}\n"
        f"- 已结算笔数: {settlement_count}\n"
        f"- 结算净值(含费用): {settlement_net:.6f}\n"
        f"- 当日结果: {direction}"
    )

    if args.preview_only:
        print(message)
        return

    send_message(message)
    print("daily_summary_sent=true")


if __name__ == "__main__":
    main()
