import csv
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class TradeRow:
    trade_id: int
    ts_open: str
    is_tradeable: bool
    settlement_pnl: float
    fees: float
    reason: str
    edge_model: str

    @property
    def gross(self) -> float:
        return self.settlement_pnl

    @property
    def net(self) -> float:
        return self.settlement_pnl - self.fees


def _sql_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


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


def _load_trades(cfg, from_ts: str, to_ts: str) -> list[TradeRow]:
    sql = f"""
SELECT
  id,
  DATE_FORMAT(ts_open, '%Y-%m-%d %H:%i:%s.%f'),
  is_tradeable,
  IFNULL(settlement_pnl, 0),
  IFNULL(fees, 0),
  IFNULL(not_tradeable_reason, ''),
  IFNULL(edge_model, '')
FROM paper_trades
WHERE ts_open >= '{_sql_escape(from_ts)}'
  AND ts_open <= '{_sql_escape(to_ts)}'
ORDER BY ts_open ASC, id ASC;
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    result: list[TradeRow] = []
    for line in rows:
        parts = line.split("\t")
        result.append(
            TradeRow(
                trade_id=int(parts[0]),
                ts_open=parts[1],
                is_tradeable=parts[2] == "1",
                settlement_pnl=float(parts[3]),
                fees=float(parts[4]),
                reason=parts[5],
                edge_model=parts[6],
            )
        )
    return result


def _max_drawdown(net_series: list[float]) -> float:
    if not net_series:
        return 0.0
    equity = 0.0
    peak = 0.0
    mdd = 0.0
    for val in net_series:
        equity += val
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > mdd:
            mdd = dd
    return mdd


def _safe_ratio(n: int, d: int) -> float:
    if d <= 0:
        return 0.0
    return n / d


def _load_low_conf_block_ratio(cfg, threshold: float, right_source: str) -> tuple[int, int, float]:
    sql_low = f"""
SELECT COUNT(*)
FROM match_candidates mc
JOIN markets lm ON lm.id = mc.poly_market_id
JOIN markets rm ON rm.id = mc.pinnacle_market_id
WHERE lm.source='polymarket'
  AND rm.source='{_sql_escape(right_source)}'
  AND mc.mapping_confidence < {threshold};
""".strip()
    sql_leaked = f"""
SELECT COUNT(*)
FROM paper_trades pt
JOIN match_candidates mc ON mc.id = pt.match_candidate_id
JOIN markets lm ON lm.id = mc.poly_market_id
JOIN markets rm ON rm.id = mc.pinnacle_market_id
WHERE lm.source='polymarket'
  AND rm.source='{_sql_escape(right_source)}'
  AND mc.mapping_confidence < {threshold}
  AND pt.is_tradeable = 1;
""".strip()
    low_count = int((_mysql_query_rows(sql_low, cfg) or ["0"])[0])
    leaked = int((_mysql_query_rows(sql_leaked, cfg) or ["0"])[0])
    blocked_ratio = _safe_ratio(low_count - leaked, low_count) if low_count > 0 else 1.0
    return low_count, leaked, blocked_ratio


def build_backtest_report(cfg, from_ts: str, to_ts: str, right_source: str, low_conf_threshold: float) -> tuple[str, list[TradeRow]]:
    trades = _load_trades(cfg, from_ts, to_ts)
    total = len(trades)
    tradeable = [t for t in trades if t.is_tradeable]
    tradeable_n = len(tradeable)
    gross = sum(t.gross for t in tradeable)
    net = sum(t.net for t in tradeable)
    fees = sum(t.fees for t in tradeable)
    wins = sum(1 for t in tradeable if t.net > 0)
    win_rate = _safe_ratio(wins, tradeable_n)
    mdd = _max_drawdown([t.net for t in tradeable])

    invalid_quote_count = sum(1 for t in trades if t.reason in ("latency_guard_failed", "missing_price_inputs"))
    suspended_skip_count = sum(1 for t in trades if t.reason == "market_suspended")
    low_count, low_leaked, low_blocked_ratio = _load_low_conf_block_ratio(
        cfg, low_conf_threshold, right_source
    )
    blocked_low_conf_count = low_count - low_leaked

    edge_models: dict[str, int] = {}
    for t in trades:
        key = t.edge_model or "unknown"
        edge_models[key] = edge_models.get(key, 0) + 1

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = []
    lines.append(f"# Backtest Report ({from_ts} -> {to_ts})")
    lines.append("")
    lines.append(f"- generated_utc: {now}")
    lines.append(f"- right_source: {right_source}")
    lines.append(f"- total_records: {total}")
    lines.append(f"- tradeable_records: {tradeable_n}")
    lines.append(f"- gross_pnl: {gross:.6f}")
    lines.append(f"- net_pnl: {net:.6f}")
    lines.append(f"- fee_total: {fees:.6f}")
    lines.append(f"- fee_ratio_on_gross_abs: {_safe_ratio(fees, abs(gross)):.6f}" if gross != 0 else "- fee_ratio_on_gross_abs: 0.000000")
    lines.append(f"- max_drawdown: {mdd:.6f}")
    lines.append(f"- win_rate: {win_rate:.6f}")
    lines.append("")
    lines.append("## Attribution")
    lines.append(f"- invalid_quote_ratio: {_safe_ratio(invalid_quote_count, total):.6f}")
    lines.append(f"- suspended_skip_ratio: {_safe_ratio(suspended_skip_count, total):.6f}")
    lines.append(
        f"- low_conf_blocked_ratio: {low_blocked_ratio:.6f} (low_conf={low_count}, leaked_to_tradeable={low_leaked})"
    )
    lines.append("")
    lines.append("## Edge Model Distribution")
    for k, v in sorted(edge_models.items(), key=lambda kv: kv[0]):
        lines.append(f"- {k}: {v}")

    return "\n".join(lines) + "\n", trades


def write_backtest_outputs(
    *,
    report_text: str,
    trades: list[TradeRow],
    output_prefix: Path,
) -> tuple[Path, Path]:
    output_prefix.parent.mkdir(parents=True, exist_ok=True)
    md_path = output_prefix.with_suffix(".md")
    csv_path = output_prefix.with_suffix(".csv")
    md_path.write_text(report_text, encoding="utf-8")

    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "trade_id",
                "ts_open",
                "is_tradeable",
                "settlement_pnl",
                "fees",
                "net_pnl",
                "not_tradeable_reason",
                "edge_model",
            ]
        )
        for t in trades:
            writer.writerow(
                [
                    t.trade_id,
                    t.ts_open,
                    1 if t.is_tradeable else 0,
                    f"{t.settlement_pnl:.8f}",
                    f"{t.fees:.8f}",
                    f"{t.net:.8f}",
                    t.reason,
                    t.edge_model,
                ]
            )
    return md_path, csv_path
