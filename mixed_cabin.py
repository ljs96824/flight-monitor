"""同航班混舱报价匹配与组合计价。"""

from __future__ import annotations

import math
import re
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation

from cabin_allocation import validate_cabin_allocation
from flight_combo_utils import normalize_combo
from price_estimator import build_display_prices, passenger_fare_rates, round_display_price


MIXED_CABIN_DISCLOSURE = (
    "混舱为两舱分别报价合成,同航班两舱库存需分别验证,"
    "能否同机混订以支付页/客服为准"
)


def _flight_key(flight) -> str:
    if not isinstance(flight, dict):
        return ""
    raw = flight.get("flight_combo")
    if not raw:
        numbers = flight.get("flight_nos") or []
        raw = "+".join(str(item) for item in numbers if str(item or "").strip())
    if not raw:
        raw = flight.get("flight_no")
    return normalize_combo(raw)


def _positive_price(value) -> Decimal | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        price = Decimal(str(value))
        if not price.is_finite() or price <= 0:
            return None
        as_float = float(price)
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None
    return price if math.isfinite(as_float) and as_float > 0 else None


def _leg_depart_date(flight) -> str:
    if not isinstance(flight, dict):
        return ""
    segments = flight.get("segments")
    first = segments[0] if isinstance(segments, (list, tuple)) and segments and isinstance(segments[0], dict) else {}
    dates = ("departure_date", "depart_date", "dep_date", "date")
    times = ("dep_time", "departure_time")
    for row, fields in ((flight, dates), (first, dates), (first, times), (flight, times)):
        for field in fields:
            text = str(row.get(field) or "").strip()
            match = re.match(r"^(\d{4}-\d{2}-\d{2})(?=[T\s]|$)", text)
            if not match or (fields == dates and match[1] != text):
                continue
            try:
                return date.fromisoformat(match[1]).isoformat()
            except ValueError:
                continue
    return ""


def _dated_flight_key(flight) -> tuple[str, str]:
    key = _flight_key(flight)
    return (key, _leg_depart_date(flight)) if key else ("", "")


def strict_leg_identity(flight, depart_date):
    """Pair cabins only when the date, marketing flights and full airport path are known."""
    segments = flight.get("segments") or []
    if not segments or not _flight_key(flight):
        return None
    airports = tuple((str(s.get("dep_airport") or "").upper(), str(s.get("arr_airport") or "").upper())
                     for s in segments)
    stamp = str(segments[0].get("dep_time") or flight.get("departure_time") or "")
    if stamp[:10] != depart_date or not all(a and b for a, b in airports):
        return None
    return depart_date, _flight_key(flight), airports


def match_mixed_cabin_oneway_strict(flights, depart_date, *, allocation, passengers, route_type):
    counts = validate_cabin_allocation(allocation, passengers)["allocation"]
    required = {c for c, members in counts.items() if any(members.values())}
    groups = {}
    for flight in flights:
        price = _positive_price(flight.get("price")) if isinstance(flight, dict) else None
        if price is None:
            continue
        cabin = flight.get("cabin_class") or "economy"
        key = strict_leg_identity(flight, depart_date)
        if cabin in required and key is not None:
            group = groups.setdefault(key, {})
            existing = group.get(cabin)
            rank = (price, str(flight.get("price_source") or flight.get("source") or ""))
            if existing is None or rank < existing[0]:
                group[cabin] = (rank, flight)
    _, rates = passenger_fare_rates(route_type)
    options = []
    for key, group in sorted(groups.items()):
        if set(group) != required:
            continue
        amount = sum(group[c][0][0] * counts[c][kind] * Decimal(str(rates[kind]))
                     for c in sorted(required) for kind in counts[c])
        options.append(dict(amount=amount, flights={c: entry[1] for c, entry in group.items()},
                            identity=key, disclosure=MIXED_CABIN_DISCLOSURE))
    return options


def match_mixed_cabin_roundtrip_strict(outbound, inbound, depart_date, return_date, *, allocation, passengers, route_type):
    opts = dict(allocation=allocation, passengers=passengers, route_type=route_type)
    return [(o, r) for o in match_mixed_cabin_oneway_strict(outbound, depart_date, **opts)
            for r in match_mixed_cabin_oneway_strict(inbound, return_date, **opts)
            if o["identity"][2][0][0] == r["identity"][2][-1][1]
            and o["identity"][2][-1][1] == r["identity"][2][0][0]]


def _business_price_map(flights) -> dict[tuple[str, str], dict]:
    result = {}
    minima = {}
    for flight in flights or []:
        if not isinstance(flight, dict):
            continue
        key = _dated_flight_key(flight)
        price = _positive_price(flight.get("price"))
        if not key[0] or price is None:
            continue
        if key not in minima or price < minima[key]:
            minima[key] = price
            result[key] = flight
    return result


def _business_reference(outbound_business, return_business):
    valid = []
    for direction, flights in (("去程", outbound_business), ("返程", return_business)):
        for flight in flights or []:
            price = _positive_price(flight.get("price")) if isinstance(flight, dict) else None
            if price is not None:
                valid.append((float(price), direction, flight))
    if not valid:
        return None
    price, direction, flight = min(valid, key=lambda item: item[0])
    return {
        "price": round_display_price(price),
        "raw_price": price,
        "direction": direction,
        "flight_combo": _flight_key(flight),
        "airline": flight.get("airline") or flight.get("airline_summary") or "",
        "source": flight.get("price_source") or flight.get("data_source") or flight.get("source") or "serpapi",
        "note": "本轮商务舱单程最低(不限航班)，仅供参照，非方案价",
    }


def _mixed_price_tiers(tree, passengers) -> dict:
    passenger_count = max(1, sum(int(value or 0) for value in passengers.values()))
    return {
        "unit_oneway": {"outbound": None, "return": None, "scope": "mixed_cabin"},
        "unit_roundtrip": None,
        "total_roundtrip_ref": tree["total"],
        "total_estimated": tree["total"],
        "per_person_estimated": round_display_price(tree["total"] / passenger_count),
        "passenger_count": passenger_count,
        "passengers": dict(passengers),
        "passenger_label": tree["passenger_label"],
        "factor": None,
        "is_roundtrip": True,
        "purchase_type": "两个单程拼接",
        "scope": "all_passengers_roundtrip",
        "mixed_cabin": True,
        "cabin_label": tree["cabin_label"],
        "note": tree["note"],
    }


def match_mixed_cabin_combinations(
    combinations,
    outbound_business_flights,
    return_business_flights,
    *,
    cabin_allocation,
    passengers,
    route_type,
) -> dict:
    """只允许同一去返航班组合命中商务报价，不做跨航班拼凑。"""
    allocation_result = validate_cabin_allocation(cabin_allocation, passengers)
    allocation = allocation_result["allocation"]
    outbound_prices = _business_price_map(outbound_business_flights)
    return_prices = _business_price_map(return_business_flights)
    priceable = []
    unpriceable = []

    for original in combinations or []:
        if not isinstance(original, dict):
            continue
        combo = deepcopy(original)
        outbound_leg = combo["outbound"] if isinstance(combo.get("outbound"), dict) else {}
        return_leg = combo["return"] if isinstance(combo.get("return"), dict) else {}
        outbound_key = _dated_flight_key(outbound_leg)
        return_key = _dated_flight_key(return_leg)
        business_outbound = outbound_prices.get(outbound_key)
        business_return = return_prices.get(return_key)
        missing = []
        for quote, (number, day), label in ((business_outbound, outbound_key, "去程航班"),
                                            (business_return, return_key, "返程航班")):
            if quote is None:
                missing.append(f"{number}({day})" if day else number or label)
        if missing:
            combo["mixed_cabin_reason"] = (
                "商务舱价未获取(该航班未见SerpAPI报价): " + "+".join(missing)
            )
            unpriceable.append(combo)
            continue

        economy_outbound = _positive_price(combo["outbound_price"] if combo.get("outbound_price") is not None else outbound_leg.get("price"))
        economy_return = _positive_price(combo["return_price"] if combo.get("return_price") is not None else return_leg.get("price"))
        if economy_outbound is None or economy_return is None:
            missing = [label for label, price in (("去程", economy_outbound), ("返程", economy_return)) if price is None]
            combo["mixed_cabin_reason"] = "经济舱有效报价缺失: " + "+".join(missing)
            unpriceable.append(combo)
            continue
        business_outbound_price = float(business_outbound["price"])
        business_return_price = float(business_return["price"])
        tree = build_display_prices(
            None,
            None,
            passengers,
            route_type,
            per_cabin_unit_prices={
                "outbound": {
                    "economy": float(economy_outbound),
                    "business": business_outbound_price,
                },
                "return": {
                    "economy": float(economy_return),
                    "business": business_return_price,
                },
            },
            cabin_allocation=allocation,
        )
        combo.update(
            {
                "mixed_cabin": True,
                "cabin_allocation": allocation,
                "cabin_label": tree["cabin_label"],
                "mixed_cabin_pricing": tree,
                "passenger_pricing": tree,
                "price_tiers": _mixed_price_tiers(tree, passengers),
                "passenger_total_price": tree["total"],
                "raw_passenger_total_price": tree["raw_total"],
                "total_price": tree["raw_total"],
                "business_outbound": business_outbound,
                "business_return": business_return,
                "business_price_source": "serpapi",
                "mixed_cabin_disclosure": MIXED_CABIN_DISCLOSURE,
                "mixed_cabin_price_notes": {
                    "economy": (
                        (combo.get("outbound") or {}).get("price_note")
                        or (combo.get("return") or {}).get("price_note")
                        or ""
                    ),
                    "business": (
                        business_outbound.get("price_note")
                        or business_return.get("price_note")
                        or "SerpAPI展示价,税费构成未拆分,以支付页为准"
                    ),
                },
            }
        )
        priceable.append(combo)

    stats = {
        "candidates": len(combinations or []),
        "full": len(priceable),
        "partial": len(unpriceable),
    }
    visible_keys = set(outbound_prices) | set(return_prices)
    return {
        "priceable": priceable,
        "unpriceable": unpriceable,
        "stats": stats,
        "matching_rate": len(priceable) / len(combinations) if combinations else 0.0,
        "business_visible_count": len(visible_keys),
        "business_reference": _business_reference(
            outbound_business_flights, return_business_flights
        ),
        "disclosure": MIXED_CABIN_DISCLOSURE,
    }
