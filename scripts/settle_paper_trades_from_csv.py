import argparse
import csv
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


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
    subprocess.run(cmd, check=True, env=env, capture_output=True, text=True)


def _sql_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _notify(message: str) -> None:
    cmd = ["python3.12", "scripts/alert_notifier.py", "--message", message]
    subprocess.run(cmd, check=False, capture_output=True, text=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Update paper_trades settlement_pnl from CSV columns: trade_id,settlement_pnl"
    )
    parser.add_argument("--csv", required=True)
    parser.add_argument("--notify-telegram", action="store_true")
    args = parser.parse_args()

    cfg = load_config()
    path = Path(args.csv)
    updated = 0

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            trade_id = (row.get("trade_id") or "").strip()
            pnl = (row.get("settlement_pnl") or "").strip()
            if not trade_id or not pnl:
                continue
            try:
                trade_id_int = int(trade_id)
                pnl_float = float(pnl)
            except ValueError:
                continue
            sql = (
                "UPDATE paper_trades "
                f"SET settlement_pnl = {pnl_float} "
                f"WHERE id = {trade_id_int};"
            )
            _mysql_exec(sql, cfg)
            updated += 1
            if args.notify_telegram:
                direction = "盈利" if pnl_float > 0 else ("亏损" if pnl_float < 0 else "持平")
                _notify(
                    "【纸面结算结果】\n"
                    f"- 交易ID: {trade_id_int}\n"
                    f"- 结算盈亏: {pnl_float:.6f}\n"
                    f"- 结果类型: {direction}\n"
                    "- 说明: 该结果来自纸面结算回填，不涉及真实资金。"
                )

    print(f"updated_settlement_rows={updated}")


if __name__ == "__main__":
    main()
