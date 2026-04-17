import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config


def mysql_query_rows(sql: str, cfg) -> list[str]:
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
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def as_int(rows: list[str], default: int = 0) -> int:
    if not rows:
        return default
    try:
        return int(float(rows[0]))
    except ValueError:
        return default


def as_float(rows: list[str], default: float = 0.0) -> float:
    if not rows:
        return default
    try:
        return float(rows[0])
    except ValueError:
        return default


def check_gates(
    cfg,
    *,
    min_manual_review_pass_rate: float,
    min_availability_7d: float,
    latency_p95_budget_ms: float,
    holdout_max_drawdown: float,
    max_suspension_ratio: float,
    min_mapping_confidence: float,
) -> dict:
    now = datetime.now(timezone.utc)
    since_7d = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")

    conflict_trade_rows = mysql_query_rows(
        """
SELECT COUNT(*)
FROM paper_trades pt
JOIN match_candidates mc ON pt.match_candidate_id = mc.id
JOIN rule_tags r1 ON r1.market_id = mc.poly_market_id
JOIN rule_tags r2 ON r2.market_id = mc.pinnacle_market_id
WHERE pt.is_tradeable = 1
  AND r1.ot_included IS NOT NULL
  AND r2.ot_included IS NOT NULL
  AND r1.ot_included <> r2.ot_included;
""".strip(),
        cfg,
    )
    unknown_in_manual = 0  # placeholder: no explicit UNKNOWN label table yet
    manual_review_pass_rate = 0.0  # placeholder until manual_decision ingestion is implemented
    gate1_pass = as_int(conflict_trade_rows) == 0 and unknown_in_manual == 0

    total_samples_7d = as_int(
        mysql_query_rows(
            f"SELECT COUNT(*) FROM latency_samples WHERE ts >= '{since_7d}';",
            cfg,
        )
    )
    ok_samples_7d = as_int(
        mysql_query_rows(
            f"SELECT COUNT(*) FROM latency_samples WHERE ts >= '{since_7d}' AND status='ok';",
            cfg,
        )
    )
    availability_7d = (ok_samples_7d / total_samples_7d) if total_samples_7d > 0 else 0.0
    p95_rows = mysql_query_rows(
        f"""
SELECT ms
FROM latency_samples
WHERE ts >= '{since_7d}' AND status='ok' AND ms IS NOT NULL
ORDER BY ms;
""".strip(),
        cfg,
    )
    p95_ms = 0.0
    if p95_rows:
        vals = [int(float(x)) for x in p95_rows]
        idx = int(round((len(vals) - 1) * 0.95))
        p95_ms = float(vals[max(0, min(idx, len(vals) - 1))])
    gate2_pass = availability_7d >= min_availability_7d and p95_ms <= latency_p95_budget_ms

    holdout_rows = mysql_query_rows(
        """
SELECT IFNULL(settlement_pnl,0) - IFNULL(fees,0) AS net
FROM paper_trades
WHERE is_tradeable = 1
ORDER BY ts_open ASC, id ASC;
""".strip(),
        cfg,
    )
    equity = 0.0
    peak = 0.0
    mdd = 0.0
    for raw in holdout_rows:
        try:
            net = float(raw)
        except ValueError:
            net = 0.0
        equity += net
        peak = max(peak, equity)
        mdd = max(mdd, peak - equity)
    gate3_pass = mdd <= holdout_max_drawdown

    report_exists = Path("data").exists() and any(Path("data").glob("report_*.md"))
    gate4_pass = report_exists

    suspension_ratio_rows = mysql_query_rows(
        """
SELECT
  IFNULL(SUM(CASE WHEN is_suspended=1 THEN 1 ELSE 0 END)/NULLIF(COUNT(*),0), 0)
FROM market_liveness;
""".strip(),
        cfg,
    )
    suspension_ratio = as_float(suspension_ratio_rows, 0.0)
    gate5_pass = suspension_ratio <= max_suspension_ratio

    low_conf_tradeable_rows = mysql_query_rows(
        f"""
SELECT COUNT(*)
FROM paper_trades pt
JOIN match_candidates mc ON pt.match_candidate_id = mc.id
WHERE pt.is_tradeable = 1
  AND mc.mapping_confidence < {min_mapping_confidence}
  AND mc.status = 'manual';
""".strip(),
        cfg,
    )
    gate6_pass = as_int(low_conf_tradeable_rows) == 0

    alert_state_file = Path("data/ingest_alert_state.json")
    cleanup_state_ok = Path("scripts/cleanup_data.py").exists()
    gate7_pass = alert_state_file.exists() and cleanup_state_ok

    return {
        "gate_1_rule": {
            "pass": gate1_pass,
            "conflict_trade_count": as_int(conflict_trade_rows),
            "unknown_in_manual_count": unknown_in_manual,
            "manual_review_pass_rate": manual_review_pass_rate,
            "required_manual_review_pass_rate": min_manual_review_pass_rate,
            "note": "manual review pass rate pending manual decision ingestion",
        },
        "gate_2_data": {
            "pass": gate2_pass,
            "availability_7d": availability_7d,
            "required_min_availability_7d": min_availability_7d,
            "p95_ms": p95_ms,
            "latency_budget_ms": latency_p95_budget_ms,
            "sample_count_7d": total_samples_7d,
        },
        "gate_3_statistics": {
            "pass": gate3_pass,
            "holdout_max_drawdown": mdd,
            "allowed_max_drawdown": holdout_max_drawdown,
            "tradeable_count": len(holdout_rows),
        },
        "gate_4_engineering": {
            "pass": gate4_pass,
            "report_exists": report_exists,
        },
        "gate_5_liveness": {
            "pass": gate5_pass,
            "suspension_ratio": suspension_ratio,
            "max_allowed_suspension_ratio": max_suspension_ratio,
        },
        "gate_6_mapping_quality": {
            "pass": gate6_pass,
            "low_conf_tradeable_count": as_int(low_conf_tradeable_rows),
            "min_mapping_confidence": min_mapping_confidence,
        },
        "gate_7_ops": {
            "pass": gate7_pass,
            "alert_state_file_exists": alert_state_file.exists(),
            "cleanup_script_exists": cleanup_state_ok,
        },
    }


def write_markdown_report(result: dict, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    lines.append("# Phase F Gate Check Report")
    lines.append("")
    all_pass = all(v.get("pass", False) for v in result.values())
    lines.append(f"- all_passed: {all_pass}")
    lines.append("")
    for gate, payload in result.items():
        lines.append(f"## {gate}")
        for k, v in payload.items():
            lines.append(f"- {k}: {v}")
        lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Check PRD gate readiness for Phase F.")
    parser.add_argument("--min-manual-review-pass-rate", type=float, default=0.95)
    parser.add_argument("--min-availability-7d", type=float, default=0.99)
    parser.add_argument("--latency-p95-budget-ms", type=float, default=3000.0)
    parser.add_argument("--holdout-max-drawdown", type=float, default=100.0)
    parser.add_argument("--max-suspension-ratio", type=float, default=0.2)
    parser.add_argument("--min-mapping-confidence", type=float, default=0.85)
    parser.add_argument("--output-md", default="data/phase_f_gate_report.md")
    args = parser.parse_args()

    cfg = load_config()
    result = check_gates(
        cfg,
        min_manual_review_pass_rate=args.min_manual_review_pass_rate,
        min_availability_7d=args.min_availability_7d,
        latency_p95_budget_ms=args.latency_p95_budget_ms,
        holdout_max_drawdown=args.holdout_max_drawdown,
        max_suspension_ratio=args.max_suspension_ratio,
        min_mapping_confidence=args.min_mapping_confidence,
    )
    write_markdown_report(result, Path(args.output_md))
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
