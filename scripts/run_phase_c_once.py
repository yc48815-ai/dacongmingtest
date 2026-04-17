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
from src.matching.event_index import build_match_candidates
from src.matching.rule_matcher import run_rule_tagging


def _mysql_query_rows(sql: str, cfg) -> list[str]:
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


def _export_manual_review_csv(
    cfg,
    confidence_threshold: float,
    left_source: str,
    right_source: str,
    output_path: Path,
) -> int:
    sql = f"""
SELECT
  mc.id,
  mc.poly_market_id,
  mc.pinnacle_market_id,
  mc.score,
  mc.mapping_method,
  mc.mapping_confidence,
  mc.status
FROM match_candidates mc
JOIN markets lm ON mc.poly_market_id = lm.id
JOIN markets rm ON mc.pinnacle_market_id = rm.id
WHERE lm.source = '{left_source}'
  AND rm.source = '{right_source}'
  AND (
    mc.mapping_confidence < {confidence_threshold}
    OR mc.mapping_method IN ('weak_fuzzy', 'fuzzy_name')
  )
ORDER BY mc.mapping_confidence ASC, mc.id ASC;
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as f:
        f.write(
            "review_label,match_candidate_id,poly_market_id,pinnacle_market_id,score,mapping_method,mapping_confidence,status,manual_decision\n"
        )
        for line in rows:
            cols = line.split("\t")
            mapping_method = cols[4]
            mapping_confidence = float(cols[5]) if cols[5] else 0.0
            if mapping_confidence >= confidence_threshold and mapping_method == "exact_key":
                review_label = "LIKELY"
            else:
                review_label = "UNKNOWN"
            f.write(
                f"{review_label},{cols[0]},{cols[1]},{cols[2]},{cols[3]},{mapping_method},{cols[5]},{cols[6]},\n"
            )
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Phase C matching and rule tagging once.")
    parser.add_argument("--left-source", default="polymarket")
    parser.add_argument("--right-source", default="pinnacle")
    parser.add_argument("--window-hours", type=int, default=6)
    parser.add_argument("--candidate-floor", type=float, default=0.25)
    parser.add_argument("--min-confidence", type=float, default=0.55)
    parser.add_argument("--auto-threshold", type=float, default=0.85)
    parser.add_argument("--manual-threshold", type=float, default=0.85)
    parser.add_argument("--export-csv", default="exports/manual_review.csv")
    args = parser.parse_args()

    cfg = load_config()
    candidate_stats = build_match_candidates(
        cfg=cfg,
        left_source=args.left_source,
        right_source=args.right_source,
        window_hours=args.window_hours,
        candidate_floor=args.candidate_floor,
        min_confidence=args.min_confidence,
        auto_threshold=args.auto_threshold,
    )
    rule_stats = run_rule_tagging(cfg)
    export_count = _export_manual_review_csv(
        cfg,
        args.manual_threshold,
        args.left_source,
        args.right_source,
        Path(args.export_csv),
    )

    print(
        json.dumps(
            {
                "match_candidates": candidate_stats,
                "rule_tags": rule_stats,
                "manual_review_rows": export_count,
                "manual_review_csv": args.export_csv,
            },
            ensure_ascii=True,
        )
    )


if __name__ == "__main__":
    main()
