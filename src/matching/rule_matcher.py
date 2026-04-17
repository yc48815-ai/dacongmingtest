import os
import re
import subprocess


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


def _detect_ot_included(text: str) -> tuple[int | None, float]:
    t = text.lower()
    include_patterns = [r"\bovertime included\b", r"\bincluding overtime\b", r"\bincludes overtime\b"]
    exclude_patterns = [r"\bovertime not included\b", r"\bexcluding overtime\b", r"\bregulation only\b"]
    for p in include_patterns:
        if re.search(p, t):
            return 1, 0.9
    for p in exclude_patterns:
        if re.search(p, t):
            return 0, 0.9
    if "overtime" in t or "ot" in t:
        return None, 0.5
    return None, 0.3


def _extract_void_rules(text: str) -> str:
    t = text.strip()
    keywords = ["void", "refund", "postponed", "abandoned", "cancelled", "canceled", "draw no bet"]
    fragments: list[str] = []
    lower = t.lower()
    for kw in keywords:
        idx = lower.find(kw)
        if idx >= 0:
            start = max(0, idx - 40)
            end = min(len(t), idx + 80)
            frag = t[start:end].replace("\n", " ").strip()
            fragments.append(frag)
    if not fragments:
        return ""
    unique = list(dict.fromkeys(fragments))
    return " | ".join(unique)[:2000]


def run_rule_tagging(cfg) -> dict[str, int]:
    sql = """
SELECT id, source, COALESCE(rules_text, '') AS rules_text
FROM markets
WHERE rules_text IS NOT NULL AND rules_text <> '';
""".strip()
    rows = _mysql_query_rows(sql, cfg)
    tagged = 0

    for line in rows:
        market_id_str, source, rules_text = line.split("\t", 2)
        market_id = int(market_id_str)
        ot_included, conf_ot = _detect_ot_included(rules_text)
        void_rules = _extract_void_rules(rules_text)
        confidence = conf_ot
        ot_sql = "NULL" if ot_included is None else str(ot_included)
        void_sql = "NULL" if not void_rules else f"'{_sql_escape(void_rules)}'"

        upsert_sql = (
            "INSERT INTO rule_tags (market_id, source, ot_included, void_rules, confidence) VALUES "
            f"({market_id}, '{_sql_escape(source)}', {ot_sql}, {void_sql}, {round(confidence, 4)}) "
            "ON DUPLICATE KEY UPDATE "
            "ot_included=VALUES(ot_included), void_rules=VALUES(void_rules), confidence=VALUES(confidence);"
        )
        _mysql_exec(upsert_sql, cfg)
        tagged += 1

    return {"scanned_markets": len(rows), "tagged_rows": tagged}
