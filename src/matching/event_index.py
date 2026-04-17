import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher


@dataclass
class MarketRow:
    market_id: int
    event_id: int | None
    source: str
    question: str
    event_name: str
    start_time: datetime | None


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


def _normalize_text(value: str) -> str:
    value = value.lower()
    value = re.sub(r"[^a-z0-9\s]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def _score_text(a: str, b: str) -> float:
    return SequenceMatcher(None, _normalize_text(a), _normalize_text(b)).ratio()


def _parse_dt(value: str) -> datetime | None:
    if not value or value == "NULL":
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def load_markets_by_source(source: str, cfg) -> list[MarketRow]:
    sql = f"""
SELECT
  m.id AS market_id,
  m.event_id,
  m.source,
  COALESCE(m.question, '') AS question,
  COALESCE(e.name, '') AS event_name,
  IFNULL(DATE_FORMAT(e.start_time, '%Y-%m-%d %H:%i:%s'), 'NULL') AS start_time
FROM markets m
LEFT JOIN events e ON m.event_id = e.id
WHERE m.source = '{_sql_escape(source)}';
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    result: list[MarketRow] = []
    for line in rows:
        parts = line.split("\t")
        market_id = int(parts[0])
        event_id = None if parts[1] in ("NULL", "") else int(parts[1])
        result.append(
            MarketRow(
                market_id=market_id,
                event_id=event_id,
                source=parts[2],
                question=parts[3],
                event_name=parts[4],
                start_time=_parse_dt(parts[5]),
            )
        )
    return result


def _within_time_window(a: datetime | None, b: datetime | None, window_hours: int) -> bool:
    if a is None or b is None:
        return True
    diff_seconds = abs((a - b).total_seconds())
    return diff_seconds <= window_hours * 3600


def _mapping_method(score: float) -> str:
    if score >= 0.95:
        return "exact_key"
    if score >= 0.80:
        return "fuzzy_name"
    return "weak_fuzzy"


def _mapping_status(confidence: float, auto_threshold: float) -> str:
    return "auto" if confidence >= auto_threshold else "manual"


def build_match_candidates(
    *,
    cfg,
    left_source: str = "polymarket",
    right_source: str = "pinnacle",
    window_hours: int = 6,
    candidate_floor: float = 0.25,
    min_confidence: float = 0.55,
    auto_threshold: float = 0.85,
) -> dict[str, int]:
    poly = load_markets_by_source(left_source, cfg)
    pinnacle = load_markets_by_source(right_source, cfg)
    created = 0
    considered = 0
    deleted_old = 0

    # Rebuild candidates for this source pair to avoid mixing old runs.
    delete_sql = f"""
DELETE mc
FROM match_candidates mc
JOIN markets lm ON mc.poly_market_id = lm.id
JOIN markets rm ON mc.pinnacle_market_id = rm.id
WHERE lm.source = '{_sql_escape(left_source)}'
  AND rm.source = '{_sql_escape(right_source)}';
""".strip()
    _mysql_exec(delete_sql, cfg)
    deleted_old = 1

    for pm in poly:
        best: tuple[MarketRow, float] | None = None
        for pn in pinnacle:
            if not _within_time_window(pm.start_time, pn.start_time, window_hours):
                continue
            considered += 1
            score_question = _score_text(pm.question, pn.question)
            score_event = _score_text(pm.event_name, pn.event_name)
            score = max(score_question, score_event)
            if best is None or score > best[1]:
                best = (pn, score)
        if best is None:
            continue
        target, confidence = best
        if confidence < candidate_floor:
            continue
        score_value = round(confidence * 100, 4)
        method = _mapping_method(confidence)
        status = _mapping_status(confidence, auto_threshold)
        if confidence < min_confidence:
            status = "manual"
            method = "weak_fuzzy"
        sql = (
            "INSERT INTO match_candidates "
            "(poly_market_id, pinnacle_market_id, score, mapping_method, mapping_confidence, status) VALUES "
            f"({pm.market_id}, {target.market_id}, {score_value}, '{method}', {round(confidence, 4)}, '{status}') "
            "ON DUPLICATE KEY UPDATE "
            "score=VALUES(score), mapping_method=VALUES(mapping_method), "
            "mapping_confidence=VALUES(mapping_confidence), status=VALUES(status);"
        )
        _mysql_exec(sql, cfg)
        created += 1

    return {
        "left_source": left_source,
        "right_source": right_source,
        "left_markets": len(poly),
        "right_markets": len(pinnacle),
        "considered_pairs": considered,
        "upserted_candidates": created,
        "rebuild_deleted_old": deleted_old,
    }
