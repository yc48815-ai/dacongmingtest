import argparse
import json
import os
import subprocess
import sys
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config
from src.ingest.polymarket_client import (  # noqa: E402
    PolymarketClient,
    extract_event_record,
    extract_market_record,
    parse_server_time_to_utc,
    utc_now_ms_str,
)


def sql_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def mysql_exec(sql: str, cfg) -> None:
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
    proc = subprocess.run(cmd, check=True, env=env, capture_output=True, text=True)
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def upsert_event(event: dict, cfg) -> int:
    start_time_sql = "NULL"
    if event["start_time"]:
        # Keep original source string in raw_json; start_time may not always be MySQL datetime format.
        start_time_sql = "NULL"
    sport_sql = "NULL" if not event["sport"] else f"'{sql_escape(str(event['sport'])[:64])}'"
    sql = (
        "INSERT INTO events (external_id, source, name, start_time, sport, raw_json) VALUES "
        f"('{sql_escape(event['external_id'])}', 'polymarket', '{sql_escape(event['name'])}', {start_time_sql}, {sport_sql}, '{sql_escape(event['raw_json'])}') "
        "ON DUPLICATE KEY UPDATE name=VALUES(name), sport=VALUES(sport), raw_json=VALUES(raw_json);"
    )
    mysql_exec(sql, cfg)
    rows = mysql_query_rows(
        "SELECT id FROM events "
        f"WHERE source='polymarket' AND external_id='{sql_escape(event['external_id'])}' LIMIT 1;",
        cfg,
    )
    return int(rows[0])


def upsert_market(market: dict, event_id: int, cfg) -> int:
    sql = (
        "INSERT INTO markets (external_id, event_id, source, question, rules_text, raw_json) VALUES "
        f"('{sql_escape(market['external_id'])}', {event_id}, 'polymarket', '{sql_escape(market['question'])}', '{sql_escape(market['rules_text'])}', '{sql_escape(market['raw_json'])}') "
        "ON DUPLICATE KEY UPDATE event_id=VALUES(event_id), question=VALUES(question), rules_text=VALUES(rules_text), raw_json=VALUES(raw_json);"
    )
    mysql_exec(sql, cfg)
    rows = mysql_query_rows(
        "SELECT id FROM markets "
        f"WHERE source='polymarket' AND external_id='{sql_escape(market['external_id'])}' LIMIT 1;",
        cfg,
    )
    return int(rows[0])


def insert_orderbook_snapshot(market_id: int, orderbook: dict, cfg) -> None:
    ts = utc_now_ms_str()
    bids_json = json.dumps(orderbook.get("bids", []), ensure_ascii=True)
    asks_json = json.dumps(orderbook.get("asks", []), ensure_ascii=True)
    sql = (
        "INSERT INTO orderbook_snapshots (market_id, source, ts, bids_json, asks_json) VALUES "
        f"({market_id}, 'polymarket', '{ts}', '{sql_escape(bids_json)}', '{sql_escape(asks_json)}');"
    )
    mysql_exec(sql, cfg)


def insert_market_liveness(
    *,
    market_id: int,
    is_suspended: bool,
    suspension_reason: str | None,
    cfg,
) -> None:
    ts = utc_now_ms_str()
    reason_sql = "NULL" if not suspension_reason else f"'{sql_escape(suspension_reason[:255])}'"
    sql = (
        "INSERT INTO market_liveness (market_id, source, ts, is_suspended, suspension_reason, resume_ts) VALUES "
        f"({market_id}, 'polymarket', '{ts}', {1 if is_suspended else 0}, {reason_sql}, NULL);"
    )
    mysql_exec(sql, cfg)


def insert_clock_skew(
    *,
    source: str,
    endpoint: str,
    server_time_raw: str | None,
    clock_skew_ms: int | None,
    raw_json: str | None,
    cfg,
) -> None:
    ts = utc_now_ms_str()
    server_time_sql = "NULL" if not server_time_raw else f"'{sql_escape(server_time_raw[:128])}'"
    skew_sql = "NULL" if clock_skew_ms is None else str(clock_skew_ms)
    raw_json_sql = "NULL" if not raw_json else f"'{sql_escape(raw_json)}'"
    sql = (
        "INSERT INTO source_clock_skew (ts, source, endpoint, server_time_raw, clock_skew_ms, raw_json) VALUES "
        f"('{ts}', '{sql_escape(source)}', '{sql_escape(endpoint)}', {server_time_sql}, {skew_sql}, {raw_json_sql});"
    )
    mysql_exec(sql, cfg)


def select_token_ids(raw_market: dict) -> list[str]:
    ids: list[str] = []
    token_id = raw_market.get("token_id") or raw_market.get("tokenId")
    if token_id:
        ids.append(str(token_id))
    clob_token_ids = raw_market.get("clobTokenIds")
    if isinstance(clob_token_ids, list):
        ids.extend(str(v) for v in clob_token_ids if v is not None)
    elif isinstance(clob_token_ids, str) and clob_token_ids.strip():
        try:
            parsed = json.loads(clob_token_ids)
            if isinstance(parsed, list):
                ids.extend(str(v) for v in parsed if v is not None)
        except json.JSONDecodeError:
            pass
    tokens = raw_market.get("tokens")
    if isinstance(tokens, list) and tokens:
        for token in tokens:
            if isinstance(token, dict):
                value = token.get("token_id") or token.get("tokenId") or token.get("id")
                if value is not None:
                    ids.append(str(value))
    # Preserve order and deduplicate.
    return list(dict.fromkeys(ids))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch polymarket markets/orderbooks and write once to MySQL.")
    parser.add_argument("--limit", type=int, default=10, help="How many markets to fetch")
    parser.add_argument("--skip-orderbook", action="store_true", help="Only ingest events/markets")
    args = parser.parse_args()

    cfg = load_config()
    client = PolymarketClient(
        markets_api_base=os.getenv("POLYMARKET_API_BASE", "https://gamma-api.polymarket.com"),
        clob_api_base=os.getenv("POLYMARKET_CLOB_BASE", "https://clob.polymarket.com"),
        timeout_seconds=cfg.probe_timeout_seconds,
    )

    try:
        markets = client.fetch_markets(limit=args.limit)
    except urllib.error.HTTPError as exc:
        print(
            json.dumps(
                {
                    "fetched_markets": 0,
                    "ingested_markets": 0,
                    "ingested_orderbooks": 0,
                    "error": f"HTTPError: {exc.code}",
                },
                ensure_ascii=True,
            )
        )
        return
    except urllib.error.URLError as exc:
        print(
            json.dumps(
                {
                    "fetched_markets": 0,
                    "ingested_markets": 0,
                    "ingested_orderbooks": 0,
                    "error": f"URLError: {exc.reason}",
                },
                ensure_ascii=True,
            )
        )
        return
    clob_time = client.fetch_clob_time()
    if clob_time is not None:
        server_raw = None
        if isinstance(clob_time, dict):
            server_raw = (
                clob_time.get("timestamp")
                or clob_time.get("serverTime")
                or clob_time.get("time")
                or clob_time.get("epoch")
                or clob_time.get("value")
            )
        parsed_server_dt = parse_server_time_to_utc(server_raw)
        skew_ms = None
        if parsed_server_dt is not None:
            skew_ms = int((datetime.now(timezone.utc) - parsed_server_dt).total_seconds() * 1000)
        insert_clock_skew(
            source="polymarket",
            endpoint="/time",
            server_time_raw=None if server_raw is None else str(server_raw),
            clock_skew_ms=skew_ms,
            raw_json=json.dumps(clob_time, ensure_ascii=True),
            cfg=cfg,
        )
    ingested_markets = 0
    ingested_orderbooks = 0
    liveness_rows = 0

    for raw_market in markets:
        market = extract_market_record(raw_market)
        if not market["external_id"]:
            continue
        event = extract_event_record(raw_market)
        event_id = upsert_event(event, cfg)
        market_id = upsert_market(market, event_id, cfg)
        ingested_markets += 1

        if args.skip_orderbook:
            continue
        token_ids = select_token_ids(raw_market)
        if not token_ids:
            insert_market_liveness(
                market_id=market_id,
                is_suspended=True,
                suspension_reason="token_id_unavailable",
                cfg=cfg,
            )
            liveness_rows += 1
            continue
        orderbook_saved = False
        last_error: str | None = None
        for token_id in token_ids:
            try:
                orderbook = client.fetch_orderbook(token_id=token_id)
                insert_orderbook_snapshot(market_id, orderbook, cfg)
                ingested_orderbooks += 1
                orderbook_saved = True
                break
            except Exception as exc:  # noqa: BLE001
                last_error = f"orderbook_fetch_failed:{type(exc).__name__}"
                continue
        insert_market_liveness(
            market_id=market_id,
            is_suspended=not orderbook_saved,
            suspension_reason=None if orderbook_saved else last_error,
            cfg=cfg,
        )
        liveness_rows += 1

    print(
        json.dumps(
            {
                "fetched_markets": len(markets),
                "ingested_markets": ingested_markets,
                "ingested_orderbooks": ingested_orderbooks,
                "liveness_rows": liveness_rows,
            },
            ensure_ascii=True,
        )
    )


if __name__ == "__main__":
    main()
