import json
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request


class PolymarketClient:
    def __init__(
        self,
        markets_api_base: str = "https://gamma-api.polymarket.com",
        clob_api_base: str = "https://clob.polymarket.com",
        timeout_seconds: float = 10.0,
    ):
        self.markets_api_base = markets_api_base.rstrip("/")
        self.clob_api_base = clob_api_base.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def _get_json(self, base_url: str, path: str, query: dict[str, str] | None = None) -> dict | list:
        url = f"{base_url}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(
            url=url,
            method="GET",
            headers={"User-Agent": "invest-workflow/0.1"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body)

    def fetch_markets(self, limit: int = 100) -> list[dict]:
        # Public endpoint, schema may evolve. We normalize common keys downstream.
        data = self._get_json(self.markets_api_base, "/markets", {"limit": str(limit)})
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            if isinstance(data.get("data"), list):
                return data["data"]
            if isinstance(data.get("markets"), list):
                return data["markets"]
        return []

    def fetch_orderbook(self, token_id: str) -> dict:
        return self._get_json(self.clob_api_base, "/book", {"token_id": token_id})

    def fetch_clob_time(self) -> dict | None:
        # CLOB /time may return server timestamp. Best-effort, optional in Phase B.
        try:
            data = self._get_json(self.clob_api_base, "/time")
            if isinstance(data, dict):
                return data
            return {"value": data}
        except Exception:  # noqa: BLE001
            return None


def parse_server_time_to_utc(server_time_raw: str | int | float | None) -> datetime | None:
    if server_time_raw is None:
        return None
    if isinstance(server_time_raw, (int, float)):
        # Treat as unix seconds or milliseconds.
        value = float(server_time_raw)
        if value > 10_000_000_000:
            value = value / 1000.0
        return datetime.fromtimestamp(value, tz=timezone.utc)

    value = str(server_time_raw).strip()
    if not value:
        return None
    if value.isdigit():
        return parse_server_time_to_utc(int(value))
    # Try ISO-like parsing
    normalized = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def utc_now_ms_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def extract_market_record(raw_market: dict) -> dict:
    external_id = str(
        raw_market.get("id")
        or raw_market.get("market_id")
        or raw_market.get("conditionId")
        or raw_market.get("slug")
        or ""
    )
    question = raw_market.get("question") or raw_market.get("description") or raw_market.get("name")
    rules_text = raw_market.get("rules") or raw_market.get("resolutionSource") or ""
    return {
        "external_id": external_id,
        "source": "polymarket",
        "question": question or "",
        "rules_text": rules_text or "",
        "raw_json": json.dumps(raw_market, ensure_ascii=True),
    }


def extract_event_record(raw_market: dict) -> dict:
    event = raw_market.get("event") if isinstance(raw_market.get("event"), dict) else {}
    external_id = str(
        event.get("id")
        or raw_market.get("eventId")
        or raw_market.get("event_id")
        or f"poly_event_{raw_market.get('slug', raw_market.get('id', 'unknown'))}"
    )
    name = event.get("title") or raw_market.get("question") or raw_market.get("description") or external_id
    start_time = event.get("startDate") or raw_market.get("endDate")
    sport = event.get("sport")
    return {
        "external_id": external_id,
        "source": "polymarket",
        "name": str(name)[:255],
        "start_time": start_time,
        "sport": sport,
        "raw_json": json.dumps(event if event else raw_market, ensure_ascii=True),
    }
