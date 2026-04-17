import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime


@dataclass
class ApiSportsConfig:
    api_base: str
    api_key: str
    bookmaker_name: str
    bookmaker_id: str | None
    sport: str
    league: str | None
    season: str | None
    date: str | None
    timeout_seconds: float = 15.0


class ApiSportsClient:
    """
    Minimal API-Sports odds adapter for testing phase.
    Expected shape: JSON with top-level "response" list.
    """

    def __init__(self, cfg: ApiSportsConfig):
        self.cfg = cfg

    @staticmethod
    def _normalize_base_url(api_base: str) -> str:
        value = api_base.strip()
        if not value.startswith("http://") and not value.startswith("https://"):
            value = f"https://{value}"
        return value.rstrip("/")

    def _get_json(self, path: str, query: dict[str, str]) -> dict:
        base = self._normalize_base_url(self.cfg.api_base)
        url = f"{base}{path}"
        url = f"{url}?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(
            url=url,
            method="GET",
            headers={
                "x-apisports-key": self.cfg.api_key,
                "User-Agent": "invest-workflow/0.1",
            },
        )
        with urllib.request.urlopen(req, timeout=self.cfg.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch_odds(self) -> list[dict]:
        query: dict[str, str] = {}
        if self.cfg.league:
            query["league"] = self.cfg.league
        if self.cfg.season:
            query["season"] = self.cfg.season
        if self.cfg.date:
            query["date"] = self.cfg.date
        data = self._get_json("/odds", query)
        response = data.get("response", [])
        return response if isinstance(response, list) else []


def _first_str(values: list[object]) -> str:
    for v in values:
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def _extract_market_meta(item: dict) -> tuple[str, str, str]:
    fixture = item.get("fixture", {}) if isinstance(item.get("fixture"), dict) else {}
    teams = item.get("teams", {}) if isinstance(item.get("teams"), dict) else {}
    league = item.get("league", {}) if isinstance(item.get("league"), dict) else {}

    fixture_id = _first_str([fixture.get("id")])
    home = _first_str([(teams.get("home") or {}).get("name") if isinstance(teams.get("home"), dict) else None])
    away = _first_str([(teams.get("away") or {}).get("name") if isinstance(teams.get("away"), dict) else None])
    event_name = _first_str([f"{home} vs {away}".strip(), fixture_id, "unknown_event"])
    sport = _first_str([league.get("name"), "unknown"])
    return fixture_id or f"api_sports_evt_{event_name}", event_name, sport


def _extract_start_time(item: dict) -> str | None:
    fixture = item.get("fixture", {}) if isinstance(item.get("fixture"), dict) else {}
    date_raw = fixture.get("date")
    if not date_raw:
        return None
    value = str(date_raw).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(value)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _extract_quote_from_bookmaker(
    item: dict,
    bookmaker_name: str,
    bookmaker_id: str | None,
) -> tuple[str, str, float | None, float | None]:
    bookmakers = item.get("bookmakers", [])
    if not isinstance(bookmakers, list):
        return "", "", None, None

    target = None
    if bookmaker_id:
        wanted_id = bookmaker_id.strip()
        for b in bookmakers:
            if not isinstance(b, dict):
                continue
            if str(b.get("id", "")).strip() == wanted_id:
                target = b
                break

    for b in bookmakers:
        if target is not None:
            break
        if not isinstance(b, dict):
            continue
        name = str(b.get("name", "")).strip().lower()
        if name == bookmaker_name.strip().lower():
            target = b
            break
    if target is None:
        return "", "", None, None

    bookmaker_id = _first_str([target.get("id"), target.get("name"), "unknown_bookmaker"])
    bets = target.get("bets", [])
    if not isinstance(bets, list) or not bets:
        return bookmaker_id, "", None, None

    # Use first bet market (commonly 1X2 or h2h) as test-phase simplification.
    bet = bets[0] if isinstance(bets[0], dict) else {}
    bet_label = _first_str([bet.get("name"), bet.get("id"), "market"])
    values = bet.get("values", [])
    if not isinstance(values, list):
        return bookmaker_id, bet_label, None, None

    odds: list[float] = []
    for row in values:
        if not isinstance(row, dict):
            continue
        odd = row.get("odd")
        try:
            odds.append(float(odd))
        except (TypeError, ValueError):
            continue
    if not odds:
        return bookmaker_id, bet_label, None, None
    # For test-phase, use min/max as bid/ask approximation.
    return bookmaker_id, bet_label, min(odds), max(odds)


def normalize_apisports_item(
    item: dict,
    bookmaker_name: str,
    bookmaker_id: str | None,
) -> dict | None:
    event_external_id, event_name, sport = _extract_market_meta(item)
    start_time = _extract_start_time(item)
    bookmaker_key, bet_label, best_bid, best_ask = _extract_quote_from_bookmaker(item, bookmaker_name, bookmaker_id)
    if not bookmaker_key:
        return None

    market_external_id = f"{event_external_id}:{bookmaker_key}:{bet_label}"
    question = f"{event_name} [{bet_label}]"
    return {
        "event_external_id": event_external_id,
        "event_name": event_name,
        "start_time": start_time,
        "sport": sport,
        "market_external_id": market_external_id,
        "question": question,
        "rules_text": "api_sports_proxy_source; verify with official rule text before production.",
        "best_bid": best_bid,
        "best_ask": best_ask,
        "raw_json": json.dumps(item, ensure_ascii=True),
    }
