"""Estimate checkout prices from flight search display prices."""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, getcontext

from log_utils import safe_log
from source_profiles import ROUTE_TYPE_ALIASES


LCC_BAG_FEES = {
    "春秋航空": 280,
    "9C": 280,
    "九元航空": 200,
    "AQ": 200,
    "乐桃航空": 350,
    "MM": 350,
    "Peach": 350,
    "捷星": 300,
    "JQ": 300,
    "Jetstar": 300,
    "酷航": 320,
    "TR": 320,
    "Scoot": 320,
    "亚洲航空": 280,
    "AK": 280,
    "AirAsia": 280,
    "Spirit": 400,
    "Frontier": 380,
}


def _to_float(value):
    try:
        if value is None or isinstance(value, bool) or value == "":
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _positive_float(value):
    number = _to_float(value)
    return number if number is not None and number > 0 else None


def _to_count(value, default=0):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def normalize_passengers_for_pricing(passengers):
    """Return a canonical passenger count dict for price estimation."""
    passengers = passengers if isinstance(passengers, dict) else {}
    normalized = {
        "adult": _to_count(passengers.get("adult")),
        "child": _to_count(passengers.get("child")),
        "elderly": _to_count(passengers.get("elderly")),
        "infant": _to_count(passengers.get("infant")),
    }
    if not any(normalized.values()):
        normalized["adult"] = 1
    return normalized


PASSENGER_FARE_RATE_SOURCE = "PASSENGER_FARE_RATES"
DISPLAY_PRICE_ROUNDING = ROUND_HALF_UP
_logged_passenger_factor_keys = set()


def reset_passenger_factor_log_cache():
    """Clear passenger fare factor log de-duplication state for tests or new processes."""
    _logged_passenger_factor_keys.clear()


def _current_round_id_for_fare_log():
    try:
        from observations_store import get_current_round

        round_id, _ = get_current_round()
        return round_id
    except Exception:
        return None


def _should_log_passenger_factor(route_key, passengers):
    key = (
        _current_round_id_for_fare_log(),
        route_key,
        passengers.get("adult", 0),
        passengers.get("child", 0),
        passengers.get("elderly", 0),
        passengers.get("infant", 0),
    )
    if key in _logged_passenger_factor_keys:
        return False
    _logged_passenger_factor_keys.add(key)
    return True


PASSENGER_FARE_RATES = {
    "domestic": {
        "adult": 1.0,
        "elderly": 1.0,
        "child": 0.50,
        "infant": 0.10,
        "note": "儿童票按国内常规5折估算,婴儿票按国内常规1折估算,实际以支付页为准",
    },
    "international": {
        "adult": 1.0,
        "elderly": 1.0,
        "child": 0.75,
        "infant": 0.10,
        "note": "儿童票按国际航线常见约75折估算,婴儿票按约1折估算,实际以支付页为准",
    },
    "greater_china": {
        "adult": 1.0,
        "elderly": 1.0,
        "child": 0.75,
        "infant": 0.10,
        "note": "儿童票按港澳台航线常见约75折估算,婴儿票按约1折估算,实际以支付页为准",
    },
}

_GREATER_CHINA_ROUTES = {"greater_china"} | {
    alias for alias, route in ROUTE_TYPE_ALIASES.items() if route == "greater_china"
}


def _route_rate_key(route_type=None):
    route = str(route_type or "").strip().lower()
    if route in {"international", "intl"}:
        return "international"
    if route in _GREATER_CHINA_ROUTES:
        return "greater_china"
    return "domestic"


def passenger_fare_rates(route_type=None):
    """Return the single source of truth for passenger fare ratios."""
    key = _route_rate_key(route_type)
    return key, PASSENGER_FARE_RATES[key]


def _passenger_ratios(route_type=None):
    _, rates = passenger_fare_rates(route_type)
    return {
        "child": rates["child"],
        "infant": rates["infant"],
        "note": rates["note"],
    }


def passenger_price_factor(passengers, route_type=None):
    passengers = normalize_passengers_for_pricing(passengers)
    route_key, rates = passenger_fare_rates(route_type)
    factor = (
        passengers.get("adult", 0) * rates["adult"]
        + passengers.get("elderly", 0) * rates["elderly"]
        + passengers.get("child", 0) * rates["child"]
        + passengers.get("infant", 0) * rates["infant"]
    )
    factor = round(factor, 2)
    if _should_log_passenger_factor(route_key, passengers):
        safe_log(
            f"[\u7968\u4ef7\u7cfb\u6570] route={route_key} "
            f"\u6210\u4eba{passengers.get('adult', 0)}x{rates['adult']} "
            f"\u513f\u7ae5{passengers.get('child', 0)}x{rates['child']} "
            f"\u8001\u4eba{passengers.get('elderly', 0)}x{rates['elderly']} "
            f"\u5a74\u513f{passengers.get('infant', 0)}x{rates['infant']} "
            f"\u5408\u8ba1={factor} \u6765\u6e90={PASSENGER_FARE_RATE_SOURCE}[{route_key}]"
        )
    return factor


def _passenger_label(passengers):
    parts = []
    for key, label in (("adult", "成人"), ("child", "儿童"), ("elderly", "老人"), ("infant", "婴儿")):
        count = _to_count((passengers or {}).get(key))
        if count:
            parts.append(f"{count}{label}")
    return "+".join(parts) or "1成人"


def _to_decimal(value) -> Decimal | None:
    try:
        if value is None or isinstance(value, bool) or value == "":
            return None
        number = Decimal(str(value))
        if not number.is_finite():
            return None
        # Reject amounts that cannot be rounded to whole yuan in this context.
        if number.adjusted() >= getcontext().prec - 1:
            number.quantize(Decimal("1"), rounding=DISPLAY_PRICE_ROUNDING)
        return number
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return None


def _positive_decimal(value):
    number = _to_decimal(value)
    return number if number is not None and number > 0 else None


def round_display_price(value) -> int | None:
    """金额展示唯一舍入口：Decimal ROUND_HALF_UP 到整数元。"""
    number = _to_decimal(value)
    if number is None or not number.is_finite():
        return None
    return int(number.quantize(Decimal("1"), rounding=DISPLAY_PRICE_ROUNDING))


def build_display_prices(
    outbound_unit_price,
    return_unit_price=None,
    passengers=None,
    route_type=None,
    *,
    per_cabin_unit_prices=None,
    cabin_allocation=None,
) -> dict:
    """自成员分项向上汇总唯一的展示金额树。"""
    normalized = normalize_passengers_for_pricing(passengers)
    route_key, rates = passenger_fare_rates(route_type)

    if per_cabin_unit_prices is not None or cabin_allocation is not None:
        from cabin_allocation import (
            CABIN_LABELS,
            CABIN_ORDER,
            PASSENGER_TYPE_LABELS,
            PASSENGER_TYPE_ORDER,
            validate_cabin_allocation,
        )

        validated = validate_cabin_allocation(cabin_allocation, normalized)
        allocation = validated["allocation"]

        def build_mixed_leg(direction):
            prices = (per_cabin_unit_prices or {}).get(direction) or {}
            cabins = {}
            all_parts = []
            raw_total = Decimal("0")
            display_total = 0
            for cabin in CABIN_ORDER:
                counts = allocation[cabin]
                if not sum(counts.values()):
                    continue
                unit_decimal = _positive_decimal(prices.get(cabin))
                if unit_decimal is None:
                    raise ValueError(f"{CABIN_LABELS[cabin]}舱{direction}缺少单价")
                cabin_parts = []
                cabin_raw_total = Decimal("0")
                cabin_display_total = 0
                for key in PASSENGER_TYPE_ORDER:
                    count = counts.get(key, 0)
                    if not count:
                        continue
                    rate = Decimal(str(rates[key]))
                    raw_unit = unit_decimal * rate
                    raw_subtotal = raw_unit * count
                    display_unit = round_display_price(raw_unit)
                    display_subtotal = int(display_unit or 0) * count
                    part = {
                        "cabin": cabin,
                        "cabin_label": CABIN_LABELS[cabin],
                        "type": key,
                        "label": PASSENGER_TYPE_LABELS[key],
                        "count": count,
                        "ratio": rates[key],
                        "raw_unit_price": float(raw_unit),
                        "raw_total": float(raw_subtotal),
                        "unit_price": display_unit,
                        "total": display_subtotal,
                    }
                    cabin_parts.append(part)
                    all_parts.append(part)
                    cabin_raw_total += raw_subtotal
                    cabin_display_total += display_subtotal
                cabins[cabin] = {
                    "label": CABIN_LABELS[cabin],
                    "unit_price": float(unit_decimal),
                    "raw_total": float(cabin_raw_total),
                    "total": cabin_display_total,
                    "component_sum": sum(item["total"] for item in cabin_parts),
                    "parts": cabin_parts,
                    "parts_by_type": {item["type"]: item for item in cabin_parts},
                }
                raw_total += cabin_raw_total
                display_total += cabin_display_total
            return {
                "unit_price": None,
                "raw_total": float(raw_total),
                "total": display_total,
                "component_sum": sum(item["total"] for item in all_parts),
                "parts": all_parts,
                "cabins": cabins,
            }

        outbound = build_mixed_leg("outbound")
        ret = (
            build_mixed_leg("return")
            if (per_cabin_unit_prices or {}).get("return")
            else None
        )
        legs = [leg for leg in (outbound, ret) if leg]
        total = sum(leg["total"] for leg in legs)
        raw_total = sum(
            (_to_decimal(leg["raw_total"]) or Decimal("0")) for leg in legs
        )
        passenger_count = sum(normalized.values()) or 1
        return {
            "outbound": outbound,
            "return": ret,
            "total": total,
            "raw_total": float(raw_total),
            "per_person_blended": round_display_price(Decimal(total) / passenger_count),
            "passenger_count": passenger_count,
            "passengers": normalized,
            "passenger_label": _passenger_label(normalized),
            "factor": None,
            "route_type": route_type or "",
            "route_rate_key": route_key,
            "note": (
                f"{rates['note']}；儿童按同舱成人价{rates['child'] * 100:g}%估算，"
                "商务舱儿童票规差异大，以实际票规为准"
            ),
            "rounding": "ROUND_HALF_UP",
            "mixed_cabin": True,
            "cabin_allocation": allocation,
            "cabin_label": validated["label"],
            "per_cabin_unit_prices": per_cabin_unit_prices,
        }

    def build_leg(unit_price):
        unit_decimal = _positive_decimal(unit_price)
        if unit_decimal is None:
            return None
        parts = []
        raw_total = Decimal("0")
        display_total = 0
        for key, label in (
            ("adult", "成人"),
            ("elderly", "老人"),
            ("child", "儿童"),
            ("infant", "婴儿"),
        ):
            count = normalized.get(key, 0)
            if not count:
                continue
            rate = Decimal(str(rates[key]))
            raw_unit = unit_decimal * rate
            raw_subtotal = raw_unit * count
            display_unit = round_display_price(raw_unit)
            display_subtotal = int(display_unit or 0) * count
            raw_total += raw_subtotal
            display_total += display_subtotal
            parts.append(
                {
                    "type": key,
                    "label": label,
                    "count": count,
                    "ratio": rates[key],
                    "raw_unit_price": float(raw_unit),
                    "raw_total": float(raw_subtotal),
                    "unit_price": display_unit,
                    "total": display_subtotal,
                }
            )
        return {
            "unit_price": float(unit_decimal),
            "raw_total": float(raw_total),
            "total": display_total,
            "component_sum": sum(item["total"] for item in parts),
            "parts": parts,
            "parts_by_type": {item["type"]: item for item in parts},
        }

    outbound = build_leg(outbound_unit_price)
    has_return_arg = return_unit_price is not None
    ret = build_leg(return_unit_price) if has_return_arg else None
    complete = outbound is not None and (not has_return_arg or ret is not None)
    legs = [leg for leg in (outbound, ret) if leg]
    total = sum(leg["total"] for leg in legs) if complete else None
    raw_total = sum(Decimal(str(leg["raw_total"])) for leg in legs) if complete else None
    passenger_count = sum(normalized.values()) or 1
    return {
        "outbound": outbound,
        "return": ret,
        "total": total,
        "raw_total": float(raw_total) if complete else None,
        "per_person_blended": round_display_price(Decimal(total) / passenger_count) if complete else None,
        "passenger_count": passenger_count,
        "passengers": normalized,
        "passenger_label": _passenger_label(normalized),
        "factor": round(passenger_price_factor(normalized, route_type), 2),
        "route_type": route_type or "",
        "route_rate_key": route_key,
        "note": rates["note"],
        "rounding": "ROUND_HALF_UP",
    }


def build_passenger_price_breakdown(unit_price, passengers, cabin=None, route_type=None):
    """Build a passenger-aware total from one adult reference price.

    The returned total is an estimate when child/infant fares are not provided
    by the data source. Adult and elderly passengers use the adult reference
    fare; child/infant ratios depend on route type.
    """
    price = _positive_float(unit_price)
    tree = build_display_prices(price, None, passengers, route_type)
    leg = tree["outbound"] or {"parts": [], "total": None}
    parts = [
        {
            key: item.get(key)
            for key in ("type", "label", "count", "ratio", "unit_price", "total")
        }
        for item in leg["parts"]
    ]
    return {
        "unit_price": price,
        "total": leg["total"],
        "factor": tree["factor"],
        "passengers": tree["passengers"],
        "passenger_label": tree["passenger_label"],
        "parts": parts,
        "cabin": cabin or "economy",
        "route_type": route_type or "",
        "note": tree["note"],
    }


def calc_total_price_for_passengers(unit_price, passengers, cabin=None, route_type=None):
    """Return the estimated total fare for all passengers from one adult price."""
    return build_passenger_price_breakdown(unit_price, passengers, cabin, route_type)["total"]


def calc_total_for_passengers(unit_price, passengers, route_type=None, cabin=None):
    """Return all-passenger total with route type before cabin for callers."""
    return calc_total_price_for_passengers(unit_price, passengers, cabin, route_type)


def _round_price(value):
    return round_display_price(value)


def build_price_tiers(
    outbound_unit_price,
    return_unit_price=None,
    passengers=None,
    route_type=None,
    purchase_type=None,
    estimated_outbound=None,
    estimated_return=None,
    total_estimated=None,
    cabin=None,
):
    """Build the five public price scopes for one plan."""
    normalized = normalize_passengers_for_pricing(passengers)
    passenger_count = sum(normalized.values()) or 1
    outbound = _positive_float(outbound_unit_price)
    has_return_arg = return_unit_price is not None
    ret = _positive_float(return_unit_price) if has_return_arg else None
    is_roundtrip = has_return_arg and ret is not None
    complete = outbound is not None and (not has_return_arg or ret is not None)

    outbound_breakdown = build_passenger_price_breakdown(outbound, normalized, cabin, route_type)
    unit_roundtrip = outbound + ret if complete and is_roundtrip else None
    total_ref = estimated_total = per_person = None
    if complete:
        total_ref = build_display_prices(outbound, ret, normalized, route_type)["total"]
        estimated_total = _round_price(_positive_float(total_estimated))
        if estimated_total is None:
            est_out = _positive_float(estimated_outbound) or outbound
            est_ret = (_positive_float(estimated_return) or ret) if is_roundtrip else None
            estimated_total = build_display_prices(est_out, est_ret, normalized, route_type)["total"]
        if estimated_total is not None:
            per_person = round_display_price(Decimal(estimated_total) / passenger_count)
    note = outbound_breakdown.get("note") or ""
    if passenger_count > 1:
        note = (
            f"{note}；多人价格按单人参考价估算，低价舱库存不足时多人下单可能重新定价，"
            "请以支付页选择实际乘机人数后的总价为准"
        )
    return {
        "unit_oneway": {
            "outbound": _round_price(outbound),
            "return": _round_price(ret) if is_roundtrip else None,
            "scope": "single_person_oneway",
        },
        "unit_roundtrip": _round_price(unit_roundtrip) if is_roundtrip else None,
        "total_roundtrip_ref": _round_price(total_ref),
        "total_estimated": _round_price(estimated_total),
        "per_person_estimated": _round_price(per_person),
        "passenger_count": passenger_count,
        "passengers": normalized,
        "passenger_label": outbound_breakdown.get("passenger_label") or _passenger_label(normalized),
        "factor": outbound_breakdown.get("factor"),
        "is_roundtrip": is_roundtrip,
        "purchase_type": purchase_type or ("roundtrip" if is_roundtrip else "oneway"),
        "route_type": route_type or "",
        "note": note,
    }


def _airline_text(flight: dict) -> str:
    parts = []
    for key in ("airline", "airline_summary"):
        if flight.get(key):
            parts.append(str(flight.get(key)))
    parts.extend(str(name) for name in flight.get("airlines") or [] if name)
    for segment in flight.get("segments") or []:
        if isinstance(segment, dict) and segment.get("airline"):
            parts.append(str(segment.get("airline")))
        if isinstance(segment, dict) and segment.get("flight_no"):
            parts.append(str(segment.get("flight_no")))
    if flight.get("flight_combo"):
        parts.append(str(flight.get("flight_combo")))
    return " / ".join(dict.fromkeys(parts))


def _unique_airlines(flight: dict) -> list[str]:
    names = []
    names.extend(str(name) for name in flight.get("airlines") or [] if name)
    for segment in flight.get("segments") or []:
        if isinstance(segment, dict) and segment.get("airline"):
            names.append(str(segment.get("airline")))
    if not names and flight.get("airline_summary"):
        names.extend(part.strip() for part in str(flight["airline_summary"]).split("/") if part.strip())
    return list(dict.fromkeys(names))


def _has_confirmed_checked_bag(flight: dict) -> bool:
    if not isinstance(flight, dict):
        return False
    def mapping(value):
        return value if isinstance(value, dict) else {}

    baggage = mapping(mapping(flight.get("fare_rules")).get("baggage"))
    if baggage.get("included") is True and any(
        _positive_float(baggage.get(key)) is not None for key in ("checked_pieces", "checked_kg")
    ):
        return True

    extra = mapping(flight.get("extra"))
    checked = mapping(mapping(extra.get("baggage_detail")).get("checked"))
    if checked.get("is_free") is True and _positive_float(checked.get("quantity")) is not None:
        return True

    bags = extra.get("baggage")
    return isinstance(bags, list) and any(
        isinstance(bag, dict) and bag.get("type") == "checked" and bag.get("is_free") is True
        and _positive_float(bag.get("quantity")) is not None for bag in bags
    )


def calc_transaction_price(flight, hard_constraints):
    """计算预估交易价 = 展示价 + 各项费用。"""

    flight = flight if isinstance(flight, dict) else {}
    hard_constraints = hard_constraints if isinstance(hard_constraints, dict) else {}
    display_price = _positive_float(flight.get("price"))
    extra_items = []
    extra_total = 0

    source = str(flight.get("data_source") or flight.get("source") or "")
    if "juhe" in source.lower():
        price_includes = flight.get("price_includes") or "含票面、机建、燃油(实时)"
    else:
        # Google Flights family sources usually include taxes, fuel surcharges,
        # and airport fees. Extras here are optional checkout costs.
        price_includes = "含税费、含燃油附加费、含机场建设费"

    airline = _airline_text(flight)
    baggage_req = hard_constraints.get("baggage", "unknown")

    fee = next((fee for name, fee in LCC_BAG_FEES.items() if name in airline), None)
    is_lcc = fee is not None
    if display_price is None:
        return {
            "display_price": None, "transaction_price": None, "estimated_price": None,
            "extra_total": 0, "extra_cost": 0, "extra_items": [], "adjustments": [],
            "price_range": [None, None], "price_excludes": ["基础票价缺失，暂无法估算实付价"],
            "confidence": "low", "is_lcc": is_lcc, "price_includes": price_includes, "tax_included": True,
        }

    if is_lcc:
        if baggage_req in ("required", "unknown") and not _has_confirmed_checked_bag(flight):
            extra_total += fee
            extra_items.append({"name": "托运行李（20kg）", "amount": fee, "note": "廉航不含免费托运"})
        extra_total += 50
        extra_items.append(
            {"name": "选座费", "amount": 50, "note": "廉航默认随机分配"}
        )

    if "小代理" in source:
        extra_total += 80
        extra_items.append({"name": "平台服务费", "amount": 80, "note": "小代理可能收取"})

    try:
        raw_stops = flight.get("stops")
        stops = 0 if isinstance(raw_stops, bool) else int(raw_stops or 0)
    except (TypeError, ValueError, OverflowError):
        stops = 0
    if stops > 0:
        airlines = _unique_airlines(flight)
        if len(airlines) > 1:
            extra_total += 200
            extra_items.append(
                {
                    "name": "跨航司行李重托",
                    "amount": 200,
                    "note": "非联程中转可能需重新办理托运",
                }
            )

    transaction_price = display_price + extra_total
    price_low = int(display_price * 0.98) if display_price > 0 else 0
    price_high = int(transaction_price * 1.05) if transaction_price > 0 else 0
    adjustments = [
        f"{item['name']}约 +¥{item['amount']}"
        + (f"（{item['note']}）" if item.get("note") else "")
        for item in extra_items
    ]

    return {
        "display_price": display_price,
        "extra_total": extra_total,
        "transaction_price": transaction_price,
        "extra_items": extra_items,
        "is_lcc": is_lcc,
        "price_includes": price_includes,
        "price_excludes": [item["name"] for item in extra_items] if extra_items else ["无额外费用"],
        # Backward-compatible fields used by existing notification code.
        "estimated_price": transaction_price,
        "extra_cost": extra_total,
        "price_range": [price_low, price_high],
        "adjustments": adjustments,
        "tax_included": True,
        "confidence": "high" if not adjustments else "medium",
    }


def estimate_real_price(flight, hard_constraints):
    """Backward-compatible alias for older analyzer imports."""
    return calc_transaction_price(flight, hard_constraints)
