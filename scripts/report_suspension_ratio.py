import argparse
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


def mysql_query(sql: str, cfg) -> list[str]:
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
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description="Report suspension_ratio grouped by sport.")
    parser.add_argument("--hours", type=int, default=24, help="Window size in hours")
    args = parser.parse_args()
    cfg = load_config()

    sql = f"""
SELECT
  COALESCE(e.sport, 'UNKNOWN') AS sport,
  COUNT(*) AS samples,
  SUM(CASE WHEN ml.is_suspended = 1 THEN 1 ELSE 0 END) AS suspended_samples,
  ROUND(
    SUM(CASE WHEN ml.is_suspended = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0),
    6
  ) AS suspension_ratio
FROM market_liveness ml
JOIN markets m ON ml.market_id = m.id
LEFT JOIN events e ON m.event_id = e.id
WHERE ml.ts >= (UTC_TIMESTAMP() - INTERVAL {args.hours} HOUR)
GROUP BY COALESCE(e.sport, 'UNKNOWN')
ORDER BY suspension_ratio DESC, samples DESC;
""".strip()

    rows = mysql_query(sql, cfg)
    print(f"suspension_ratio report window: last {args.hours}h")
    print(f"{'sport':20} {'samples':>8} {'suspended':>10} {'ratio':>10}")
    print("-" * 54)
    if not rows:
        print("no data")
        return
    for row in rows:
        sport, samples, suspended, ratio = row.split("\t")
        print(f"{sport[:20]:20} {int(samples):8d} {int(suspended):10d} {float(ratio):10.6f}")


if __name__ == "__main__":
    main()
