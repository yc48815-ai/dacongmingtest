import argparse
import json
import logging
import os
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from src.config import load_config


logger = logging.getLogger("latency_probe")


def probe_once(url: str, timeout_seconds: float) -> tuple[int | None, str, str | None]:
    start = time.perf_counter()
    try:
        req = urllib.request.Request(url=url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_seconds) as response:
            _ = response.read(256)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            status = "ok" if 200 <= response.status < 400 else f"http_{response.status}"
            return elapsed_ms, status, None
    except urllib.error.HTTPError as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return elapsed_ms, f"http_{exc.code}", str(exc)
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return elapsed_ms, "error", f"{type(exc).__name__}: {exc}"


def _escape_sql_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def write_sample_to_mysql(
    *,
    mysql_host: str,
    mysql_port: int,
    mysql_user: str,
    mysql_password: str,
    mysql_database: str,
    target: str,
    ms: int | None,
    status: str,
    error: str | None,
) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    safe_target = _escape_sql_string(target)
    safe_status = _escape_sql_string(status)
    safe_error = "NULL" if error is None else f"'{_escape_sql_string(error)}'"
    ms_sql = "NULL" if ms is None else str(ms)

    sql = (
        "INSERT INTO latency_samples (ts, target, ms, status, error) "
        f"VALUES ('{ts}', '{safe_target}', {ms_sql}, '{safe_status}', {safe_error});"
    )

    env = os.environ.copy()
    env["MYSQL_PWD"] = mysql_password
    cmd = [
        "mysql",
        "-h",
        mysql_host,
        "-P",
        str(mysql_port),
        "-u",
        mysql_user,
        mysql_database,
        "-e",
        sql,
    ]
    subprocess.run(cmd, check=True, env=env, capture_output=True, text=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe endpoint latency and write sample to MySQL.")
    parser.add_argument(
        "--target",
        default="polymarket_health",
        help="Target label stored in latency_samples.target",
    )
    parser.add_argument(
        "--url",
        default="https://clob.polymarket.com/health",
        help="HTTP endpoint for latency probing",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )

    cfg = load_config()
    ms, status, error = probe_once(args.url, timeout_seconds=cfg.probe_timeout_seconds)

    try:
        write_sample_to_mysql(
            mysql_host=cfg.mysql_host,
            mysql_port=cfg.mysql_port,
            mysql_user=cfg.mysql_user,
            mysql_password=cfg.mysql_password,
            mysql_database=cfg.mysql_database,
            target=args.target,
            ms=ms,
            status=status,
            error=error,
        )
        logger.info(
            "sample_saved target=%s status=%s ms=%s error=%s",
            args.target,
            status,
            ms,
            error,
        )
    except subprocess.CalledProcessError as exc:
        logger.exception("failed_to_write_mysql")
        logger.error("mysql_stderr=%s", exc.stderr.strip() if exc.stderr else "")

    # Print JSON so scripts/cron can parse outcome easily.
    print(
        json.dumps(
            {
                "target": args.target,
                "url": args.url,
                "status": status,
                "ms": ms,
                "error": error,
            },
            ensure_ascii=True,
        )
    )


if __name__ == "__main__":
    main()
