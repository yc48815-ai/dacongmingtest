from dataclasses import dataclass


@dataclass
class DepthVwapResult:
    vwap_ask: float | None
    filled_notional: float
    unfilled_notional: float
    consumed_levels: int


def _to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_price_size(level: dict) -> tuple[float | None, float | None]:
    price = _to_float(level.get("price"))
    if price is None:
        price = _to_float(level.get("px"))
    size = _to_float(level.get("size"))
    if size is None:
        size = _to_float(level.get("quantity"))
    if size is None:
        size = _to_float(level.get("amount"))
    return price, size


def calc_vwap_ask(asks: list[dict], notional_usd: float, depth_levels: int) -> DepthVwapResult:
    if notional_usd <= 0:
        return DepthVwapResult(vwap_ask=None, filled_notional=0.0, unfilled_notional=0.0, consumed_levels=0)
    if depth_levels <= 0:
        return DepthVwapResult(
            vwap_ask=None,
            filled_notional=0.0,
            unfilled_notional=notional_usd,
            consumed_levels=0,
        )

    remaining = notional_usd
    total_cost = 0.0
    total_shares = 0.0
    consumed = 0

    for level in asks[:depth_levels]:
        price, size = _extract_price_size(level)
        if price is None or size is None or price <= 0 or size <= 0:
            continue
        level_notional = price * size
        if level_notional <= 0:
            continue
        take_notional = min(remaining, level_notional)
        take_shares = take_notional / price
        total_cost += take_notional
        total_shares += take_shares
        remaining -= take_notional
        consumed += 1
        if remaining <= 1e-9:
            remaining = 0.0
            break

    if total_shares <= 0:
        return DepthVwapResult(
            vwap_ask=None,
            filled_notional=0.0,
            unfilled_notional=notional_usd,
            consumed_levels=consumed,
        )
    return DepthVwapResult(
        vwap_ask=total_cost / total_shares,
        filled_notional=total_cost,
        unfilled_notional=remaining,
        consumed_levels=consumed,
    )
