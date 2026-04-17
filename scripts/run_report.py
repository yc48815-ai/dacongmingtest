import argparse
import math
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config
from src.report.backtest_report import build_backtest_report, write_backtest_outputs


def percentile(values: list[int], p: float) -> float | None:
    if not values:
        return None
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    d0 = sorted_vals[f] * (c - k)
    d1 = sorted_vals[c] * (k - f)
    return float(d0 + d1)


def mysql_query(sql: str) -> list[str]:
    cfg = load_config()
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
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return lines


def sql_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def run_latency_report(hours: int) -> None:
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    since_str = since.strftime("%Y-%m-%d %H:%M:%S")

    targets = mysql_query(
        f"SELECT DISTINCT target FROM latency_samples WHERE ts >= '{since_str}' ORDER BY target;"
    )

    if not targets:
        print(f"No latency samples found in last {hours} hours.")
        return

    print(f"Latency report window: last {hours}h (since {since_str} UTC)")
    print("-" * 90)
    print(f"{'target':30} {'count':>8} {'ok':>8} {'timeout_rate%':>14} {'p50_ms':>10} {'p95_ms':>10}")
    print("-" * 90)

    for target in targets:
        safe_target = sql_escape(target)
        total = int(
            mysql_query(
                "SELECT COUNT(*) FROM latency_samples "
                f"WHERE ts >= '{since_str}' AND target = '{safe_target}';"
            )[0]
        )
        ok = int(
            mysql_query(
                "SELECT COUNT(*) FROM latency_samples "
                f"WHERE ts >= '{since_str}' AND target = '{safe_target}' "
                "AND status = 'ok';"
            )[0]
        )
        timeout_or_error = total - ok
        timeout_rate = (timeout_or_error / total * 100) if total else 0.0

        ms_lines = mysql_query(
            "SELECT ms FROM latency_samples "
            f"WHERE ts >= '{since_str}' AND target = '{safe_target}' "
            "AND status = 'ok' AND ms IS NOT NULL ORDER BY ms;"
        )
        ms_values = [int(line) for line in ms_lines]
        p50 = percentile(ms_values, 0.50)
        p95 = percentile(ms_values, 0.95)

        p50_s = "-" if p50 is None else f"{p50:.1f}"
        p95_s = "-" if p95 is None else f"{p95:.1f}"
        print(f"{target:30} {total:8d} {ok:8d} {timeout_rate:14.2f} {p50_s:>10} {p95_s:>10}")

    print("-" * 90)


def run_backtest_report(from_ts: str, to_ts: str, right_source: str, low_conf_threshold: float) -> None:
    cfg = load_config()
    report_text, trades = build_backtest_report(cfg, from_ts, to_ts, right_source, low_conf_threshold)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = Path("data") / f"report_{stamp}"
    md_path, csv_path = write_backtest_outputs(report_text=report_text, trades=trades, output_prefix=prefix)
    print(report_text)
    print(f"report_md={md_path}")
    print(f"report_csv={csv_path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run latency report (--hours) or backtest report (--from/--to)."
    )
    parser.add_argument("--hours", type=int, default=24, help="Latency report window in hours")
    parser.add_argument("--from", dest="from_ts", default="", help="Backtest start time: YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--to", dest="to_ts", default="", help="Backtest end time: YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--right-source", default="api_sports", help="Right side source for backtest attribution")
    parser.add_argument("--low-conf-threshold", type=float, default=0.85)
    args = parser.parse_args()

    if args.from_ts and args.to_ts:
        run_backtest_report(args.from_ts, args.to_ts, args.right_source, args.low_conf_threshold)
    else:
        run_latency_report(args.hours)


if __name__ == "__main__":
    main()
