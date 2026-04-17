import json
import os
import subprocess
from dataclasses import dataclass

from src.sim.depth_vwap import DepthVwapResult, calc_vwap_ask


@dataclass
class PaperEngineConfig:
    notional_usd: float
    depth_levels: int
    edge_threshold: float
    stale_threshold_ms: int
    poly_fee_rate: float
    hedge_fee_rate: float
    min_mapping_confidence: float
    right_source: str
    chain_exec_ok: bool
    edge_model: str = "v1_depth_fee_guard"
    notify_telegram: bool = False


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


def _load_latest_latency_ms(cfg) -> int | None:
    rows = _mysql_query_rows(
        "SELECT ms FROM latency_samples WHERE target='polymarket_health' ORDER BY id DESC LIMIT 1;",
        cfg,
    )
    if not rows:
        return None
    try:
        return int(rows[0])
    except ValueError:
        return None


def _load_candidates(cfg, right_source: str, min_mapping_confidence: float) -> list[tuple[int, int, int, float]]:
    sql = f"""
SELECT mc.id, mc.poly_market_id, mc.pinnacle_market_id, mc.mapping_confidence
FROM match_candidates mc
JOIN markets lm ON mc.poly_market_id = lm.id
JOIN markets rm ON mc.pinnacle_market_id = rm.id
WHERE lm.source = 'polymarket'
  AND rm.source = '{_sql_escape(right_source)}'
  AND mc.mapping_confidence >= {min_mapping_confidence}
  AND mc.status = 'auto'
ORDER BY mc.id ASC;
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    result: list[tuple[int, int, int, float]] = []
    for line in rows:
        parts = line.split("\t")
        result.append((int(parts[0]), int(parts[1]), int(parts[2]), float(parts[3])))
    return result


def _load_orderbook(poly_market_id: int, cfg) -> tuple[str, list[dict]]:
    sql = f"""
SELECT DATE_FORMAT(ts, '%Y-%m-%d %H:%i:%s.%f'), asks_json
FROM orderbook_snapshots
WHERE market_id = {poly_market_id}
ORDER BY ts DESC, id DESC
LIMIT 1;
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    if not rows:
        return "", []
    ts, asks_json = rows[0].split("\t", 1)
    try:
        asks = json.loads(asks_json)
    except json.JSONDecodeError:
        asks = []
    return ts, asks if isinstance(asks, list) else []


def _load_right_quote(right_market_id: int, cfg) -> float | None:
    sql = f"""
SELECT mid, best_bid, best_ask
FROM quotes
WHERE market_id = {right_market_id}
ORDER BY ts DESC, id DESC
LIMIT 1;
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    if not rows:
        return None
    parts = rows[0].split("\t")
    for raw in parts:
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def _is_suspended(poly_market_id: int, cfg) -> bool:
    sql = f"""
SELECT is_suspended
FROM market_liveness
WHERE market_id = {poly_market_id}
ORDER BY ts DESC, id DESC
LIMIT 1;
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    if not rows:
        return False
    return rows[0] == "1"


def _insert_paper_trade(
    *,
    match_candidate_id: int,
    ts_open: str,
    poly_vwap: float | None,
    right_equiv: float | None,
    fees: float,
    edge_model: str,
    scenario: str,
    is_tradeable: bool,
    reason: str | None,
    cfg,
) -> None:
    poly_sql = "NULL" if poly_vwap is None else str(round(poly_vwap, 8))
    right_sql = "NULL" if right_equiv is None else str(round(right_equiv, 8))
    reason_sql = "NULL" if not reason else f"'{_sql_escape(reason[:128])}'"
    dedupe_sql = f"""
SELECT COUNT(*)
FROM paper_trades
WHERE match_candidate_id = {match_candidate_id}
  AND ts_open = '{_sql_escape(ts_open)}'
  AND scenario = '{_sql_escape(scenario)}';
""".strip()
    exists = _mysql_query_rows(dedupe_sql, cfg)
    if exists and exists[0] != "0":
        return
    insert_sql = f"""
INSERT INTO paper_trades (
  ts_open, match_candidate_id, poly_vwap, pinnacle_equiv, fees, edge_model, scenario, is_tradeable, not_tradeable_reason
) VALUES (
  '{_sql_escape(ts_open)}',
  {match_candidate_id},
  {poly_sql},
  {right_sql},
  {round(fees, 8)},
  '{_sql_escape(edge_model[:64])}',
  '{_sql_escape(scenario[:8])}',
  {1 if is_tradeable else 0},
  {reason_sql}
);
""".strip()
    _mysql_exec(insert_sql, cfg)


def _notify(message: str) -> None:
    cmd = ["python3.12", "scripts/alert_notifier.py", "--message", message]
    subprocess.run(cmd, check=False, capture_output=True, text=True)


def run_paper_engine(cfg, engine_cfg: PaperEngineConfig) -> dict:
    candidates = _load_candidates(cfg, engine_cfg.right_source, engine_cfg.min_mapping_confidence)
    latency_ms = _load_latest_latency_ms(cfg)

    inserted = 0
    explanations: list[str] = []

    for candidate_id, poly_market_id, right_market_id, mapping_conf in candidates:
        ts_open, asks = _load_orderbook(poly_market_id, cfg)
        if not ts_open:
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open="1970-01-01 00:00:00.000000",
                poly_vwap=None,
                right_equiv=None,
                fees=0.0,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="missing_orderbook",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(f"candidate={candidate_id} not_tradeable missing_orderbook")
            continue

        if _is_suspended(poly_market_id, cfg):
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open=ts_open,
                poly_vwap=None,
                right_equiv=None,
                fees=0.0,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="market_suspended",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(f"candidate={candidate_id} not_tradeable market_suspended")
            continue

        if latency_ms is not None and latency_ms > engine_cfg.stale_threshold_ms:
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open=ts_open,
                poly_vwap=None,
                right_equiv=None,
                fees=0.0,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="latency_guard_failed",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(
                f"candidate={candidate_id} not_tradeable latency={latency_ms} threshold={engine_cfg.stale_threshold_ms}"
            )
            continue

        if not engine_cfg.chain_exec_ok:
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open=ts_open,
                poly_vwap=None,
                right_equiv=None,
                fees=0.0,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="chain_exec_filter_failed",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(f"candidate={candidate_id} not_tradeable chain_exec_filter_failed")
            continue

        vwap: DepthVwapResult = calc_vwap_ask(asks, engine_cfg.notional_usd, engine_cfg.depth_levels)
        right_equiv = _load_right_quote(right_market_id, cfg)
        if vwap.vwap_ask is None or right_equiv is None:
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open=ts_open,
                poly_vwap=None,
                right_equiv=right_equiv,
                fees=0.0,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="missing_price_inputs",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(f"candidate={candidate_id} not_tradeable missing_price_inputs")
            continue

        fees = (engine_cfg.poly_fee_rate + engine_cfg.hedge_fee_rate) * max(vwap.filled_notional, 0.0)
        edge_abs = (right_equiv - vwap.vwap_ask) * engine_cfg.notional_usd - fees
        edge_ratio = edge_abs / engine_cfg.notional_usd if engine_cfg.notional_usd > 0 else -999.0

        if vwap.unfilled_notional > 0:
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open=ts_open,
                poly_vwap=vwap.vwap_ask,
                right_equiv=right_equiv,
                fees=fees,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="insufficient_depth",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(
                f"candidate={candidate_id} not_tradeable insufficient_depth filled={vwap.filled_notional:.2f} "
                f"unfilled={vwap.unfilled_notional:.2f}"
            )
            continue

        if edge_ratio <= engine_cfg.edge_threshold:
            _insert_paper_trade(
                match_candidate_id=candidate_id,
                ts_open=ts_open,
                poly_vwap=vwap.vwap_ask,
                right_equiv=right_equiv,
                fees=fees,
                edge_model=engine_cfg.edge_model,
                scenario="A",
                is_tradeable=False,
                reason="edge_below_threshold",
                cfg=cfg,
            )
            inserted += 1
            explanations.append(
                f"candidate={candidate_id} not_tradeable edge_ratio={edge_ratio:.5f} threshold={engine_cfg.edge_threshold:.5f}"
            )
            continue

        _insert_paper_trade(
            match_candidate_id=candidate_id,
            ts_open=ts_open,
            poly_vwap=vwap.vwap_ask,
            right_equiv=right_equiv,
            fees=fees,
            edge_model=engine_cfg.edge_model,
            scenario="A",
            is_tradeable=True,
            reason=None,
            cfg=cfg,
        )
        inserted += 1
        explanations.append(
            f"candidate={candidate_id} tradeable mapping={mapping_conf:.4f} poly_vwap={vwap.vwap_ask:.5f} "
            f"right={right_equiv:.5f} fees={fees:.4f} edge_ratio={edge_ratio:.5f} levels={vwap.consumed_levels}"
        )
        if engine_cfg.notify_telegram:
            _notify(
                "【纸面开仓信号】\n"
                f"- 候选ID: {candidate_id}\n"
                f"- 对侧来源: {engine_cfg.right_source}\n"
                f"- Polymarket深度成交均价(VWAP): {vwap.vwap_ask:.5f}\n"
                f"- 对冲等价价格: {right_equiv:.5f}\n"
                f"- 估算总费用: {fees:.4f}\n"
                f"- 扣费后边际(edge): {edge_ratio:.5f}\n"
                f"- 模型版本: {engine_cfg.edge_model}\n"
                "- 说明: 该消息为纸面模拟，不会真实下单。"
            )

    return {
        "candidate_count": len(candidates),
        "inserted_or_marked": inserted,
        "latency_ms": latency_ms,
        "explanations": explanations,
    }
