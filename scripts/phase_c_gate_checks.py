import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


def mysql_query_one(sql: str, cfg) -> int:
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
    value = (proc.stdout.strip().splitlines() or ["0"])[0]
    return int(value)


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase C gate assertions.")
    parser.add_argument(
        "--min-confidence",
        type=float,
        default=0.85,
        help="Low-confidence threshold for exclusion checks",
    )
    args = parser.parse_args()
    cfg = load_config()

    # Gate A: conflicting rule pairs must not appear in PnL-relevant trades.
    conflict_in_trades_sql = """
SELECT COUNT(*)
FROM paper_trades pt
JOIN match_candidates mc ON pt.match_candidate_id = mc.id
JOIN rule_tags rp ON rp.market_id = mc.poly_market_id
JOIN rule_tags rn ON rn.market_id = mc.pinnacle_market_id
WHERE rp.ot_included IS NOT NULL
  AND rn.ot_included IS NOT NULL
  AND rp.ot_included <> rn.ot_included;
""".strip()

    # Gate B: low-confidence + manual (unconfirmed) mappings must not enter paper_trades.
    low_conf_unconfirmed_sql = f"""
SELECT COUNT(*)
FROM paper_trades pt
JOIN match_candidates mc ON pt.match_candidate_id = mc.id
WHERE mc.mapping_confidence < {args.min_confidence}
  AND mc.status = 'manual';
""".strip()

    conflict_in_trades = mysql_query_one(conflict_in_trades_sql, cfg)
    low_conf_unconfirmed = mysql_query_one(low_conf_unconfirmed_sql, cfg)

    result = {
        "gate_conflict_pairs_in_trades": {
            "count": conflict_in_trades,
            "passed": conflict_in_trades == 0,
        },
        "gate_low_conf_unconfirmed_in_trades": {
            "count": low_conf_unconfirmed,
            "passed": low_conf_unconfirmed == 0,
            "threshold": args.min_confidence,
        },
        "all_passed": conflict_in_trades == 0 and low_conf_unconfirmed == 0,
    }
    print(json.dumps(result, ensure_ascii=True))

    if not result["all_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
