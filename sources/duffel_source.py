"""Duffel flight offers adapter using the REST API directly."""

from __future__ import annotations

import math
import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import httpx

import flight_time
from atomic_json_store import replace_lone_surrogates
from log_utils import redact_text, safe_log
from sources.base import FlightSource


DUFFEL_URL = "https://api.duffel.com/air/offer_requests"


def _sanitize_duffel_text(text, token):
    text = str(text)
    if token:
        text = text.replace(token, "***")
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer ***", text)
    text = re.sub(r"(?i)\b((?:access_|duffel_)?token|api_key|authorization)\s*=\s*[^\s,;&]+", r"\1=***", text)
    return redact_text(text)


def _clean_response(value, token):
    # Raw responses can be persisted too, including errors echoed by the provider.
    if isinstance(value, dict):
        return {key: _clean_response(item, token) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean_response(item, token) for item in value]
    if isinstance(value, str):
        return _sanitize_duffel_text(value, token)
    return value


def _amount(value):
    if isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return amount if math.isfinite(amount) and amount >= 0 else None


def _dict_items(items):
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                yield item


def _duffel_positive_allowance(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < float("inf")


def _parse_duffel_condition(condition):
    if not isinstance(condition, dict) or not isinstance(condition.get("allowed"), bool):
        return None, None
    if not condition["allowed"]:
        return False, None
    unknown = "退改费用待确认"
    try:
        amount = Decimal(str(condition.get("penalty_amount")))
    except InvalidOperation:
        return True, unknown
    if not amount.is_finite() or amount < 0:
        return True, unknown
    if not amount:
        return True, "免费"
    currency = str(condition.get("penalty_currency") or "").strip().upper()
    if not currency:
        return True, unknown
    text = format(amount, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return True, f"¥{text}" if currency in {"CNY", "RMB"} else f"{currency} {text}"



def _format_time(value) -> str:
    if not value:
        return ""
    text = str(value)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.utcoffset() is not None and dt.utcoffset().seconds % 60 != 0:
        # G9: analyzer cannot consume offset seconds; keep the legacy display only.
        return dt.strftime("%Y-%m-%d %H:%M")
    if dt.utcoffset() is not None:
        return dt.isoformat(sep=" ", timespec="minutes")
    return dt.strftime("%Y-%m-%d %H:%M")


def _duration_minutes(value) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 and (isinstance(value, int) or math.isfinite(value)) else 0

    text = str(value)
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", text)
    if match:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2) or 0)
        return hours * 60 + minutes

    return 0


def _layover_minutes(arr_time: str, dep_time: str) -> int:
    return flight_time.calculate_layover_minutes(arr_time, dep_time)


class DuffelSource(FlightSource):
    name = "duffel"

    def __init__(self):
        token = os.environ.get("DUFFEL_TOKEN")
        if not token:
            raise RuntimeError("DUFFEL_TOKEN is not set")
        self.token = token

    def fetch(self, origin, dest, date_str, cabin_class: str = "economy"):
        payload = {
            "data": {
                "slices": [
                    {
                        "origin": origin,
                        "destination": dest,
                        "departure_date": date_str,
                    }
                ],
                "passengers": [{"type": "adult"}],
                "cabin_class": cabin_class,
                "return_offers": True,
            }
        }
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Duffel-Version": "v2",
            "Content-Type": "application/json",
        }

        response = httpx.post(DUFFEL_URL, json=payload, headers=headers, timeout=30)
        safe_log(f"[Duffel] 状态码: {response.status_code}")
        response.raise_for_status()

        result = {
            "flights": [], "raw_result_count": 0, "invalid_offer_count": 0,
            "price_insights": None, "source": self.name, "source_status": "failed", "raw": {},
        }
        try:
            raw_json = response.json()
        except ValueError as exc:
            reason = "响应JSON解析失败"
            error = _sanitize_duffel_text(exc, self.token) or reason
            safe_log(f"[Duffel] {reason}: {error[:180]}")
            return {**result, "error": error, "reason": reason}

        results, replaced = replace_lone_surrogates(raw_json)
        if replaced:
            safe_log(f"[Duffel] 已清洗孤立代理项: {replaced}")
        if isinstance(results, dict):
            result["raw"] = _clean_response(results, self.token)
        else:
            result["raw"] = {"invalid_root_type": type(results).__name__}
        data = result["raw"].get("data")
        offers = data.get("offers") if isinstance(data, dict) else None
        if not isinstance(offers, list):
            reason = "响应结构异常：缺少有效的 data.offers 列表"
            safe_log(f"[Duffel] {reason}")
            return {**result, "error": reason, "reason": reason}
        if not offers:
            return {**result, "source_status": "empty", "reason": "HTTP成功但空结果"}

        flights = []
        for index, offer in enumerate(offers):
            try:
                flight = self._parse_offer(offer, cabin_class)
                if flight is not None:
                    flights.append(flight)
                    continue
                reason = "invalid_offer"
            except Exception as exc:
                reason = type(exc).__name__
            identifier = offer.get("id") if isinstance(offer, dict) else None
            offer_id = identifier if isinstance(identifier, str) else "-"
            safe_log(f"[Duffel] 跳过坏报价 index={index} offer_id={ascii(offer_id)[:64]} reason={reason}")

        invalid = len(offers) - len(flights)
        result.update(raw_result_count=len(offers), invalid_offer_count=invalid)
        if not flights:
            reason = "HTTP成功但无有效报价"
            return {**result, "error": f"{reason}(invalid={invalid}/{len(offers)})", "reason": reason}
        return {**result, "source_status": "success", "flights": sorted(flights, key=lambda item: item["price"])}

    def _parse_offer(self, offer: dict, cabin_class: str = "economy") -> dict | None:
        if not isinstance(offer, dict):
            return None
        price = _amount(offer.get("total_amount"))
        slices = offer.get("slices")
        if not price or not isinstance(slices, list) or not slices:
            return None
        currency = offer.get("total_currency")
        if currency is None or isinstance(currency, (bool, dict, list)):
            currency = ""
        segments = []
        raw_times = []

        # Reject a broken itinerary as a unit; dropping one leg can invent a nonstop flight.
        for offer_slice in slices:
            legs = offer_slice.get("segments") if isinstance(offer_slice, dict) else None
            if not isinstance(legs, list) or not legs:
                return None
            fare_brand_name = offer_slice.get("fare_brand_name") or "Economy"
            for segment in legs:
                if not isinstance(segment, dict):
                    return None
                if any(segment.get(k) is not None and not isinstance(segment[k], dict)
                       for k in ("marketing_carrier", "origin", "destination", "aircraft")):
                    return None
                if segment.get("passengers") is not None and not isinstance(segment["passengers"], list):
                    return None
                carrier = segment.get("marketing_carrier") or {}
                origin = segment.get("origin") or {}
                destination = segment.get("destination") or {}
                number = segment.get("marketing_carrier_flight_number")
                if not isinstance(number, (str, int)) or isinstance(number, bool):
                    number = ""
                number = str(number).strip()
                airports = (origin.get("iata_code"), destination.get("iata_code"))
                if not number and not any(isinstance(code, str) and code.strip() for code in airports):
                    return None
                flight_no = f"{carrier.get('iata_code') or ''} {number}".strip() if number else ""
                dep_time = _format_time(segment.get("departing_at"))
                arr_time = _format_time(segment.get("arriving_at"))
                raw_times.append((segment.get("departing_at"), segment.get("arriving_at")))

                segments.append(
                    {
                        "flight_no": flight_no,
                        "airline": carrier.get("name", ""),
                        "aircraft": (segment.get("aircraft") or {}).get("name", ""),
                        "dep_airport": origin.get("iata_code", ""),
                        "dep_city": origin.get("city_name") or origin.get("name", ""),
                        "dep_time": dep_time,
                        "arr_airport": destination.get("iata_code", ""),
                        "arr_city": destination.get("city_name")
                        or destination.get("name", ""),
                        "arr_time": arr_time,
                        "duration_min": _duration_minutes(segment.get("duration")),
                        "cabin_class": fare_brand_name,
                    }
                )

        if not segments:
            return None

        layovers = []
        for index, segment in enumerate(segments[:-1]):
            next_segment = segments[index + 1]
            calculation_times = (segment.get("arr_time", ""), next_segment.get("dep_time", ""))
            raw_pair = (raw_times[index][1], raw_times[index + 1][0])
            raw_parsed = tuple(flight_time.parse_flight_datetime(value) for value in raw_pair)
            if any(dt is not None and dt.utcoffset() is not None
                   and dt.utcoffset().seconds % 60 != 0 for dt in raw_parsed):
                # G9 display loses offsets; elapsed time must still use the original instants.
                calculation_times = raw_pair
            parsed = tuple(flight_time.parse_flight_datetime(value) for value in calculation_times)
            wait = _layover_minutes(*calculation_times)
            computed_zero = (wait == 0 and all(dt is not None for dt in parsed)
                             and (parsed[0].utcoffset() is None) == (parsed[1].utcoffset() is None))
            layovers.append(
                {
                    "city": segment.get("arr_city") or segment.get("arr_airport"),
                    "airport": segment.get("arr_airport", ""),
                    "wait_minutes": wait,
                }
            )
            if computed_zero:
                # Consumed by collector before a flight enters a delivery payload.
                layovers[-1]["_wait_computed"] = True

        total_duration_min = sum(segment.get("duration_min") or 0 for segment in segments)
        total_duration_min += sum(layover.get("wait_minutes") or 0 for layover in layovers)
        airlines = list(
            dict.fromkeys(
                segment.get("airline", "")
                for segment in segments
                if segment.get("airline")
            )
        )
        flight_nos = [
            segment.get("flight_no", "") for segment in segments if segment.get("flight_no")
        ]
        conditions = offer.get("conditions")
        conditions = conditions if isinstance(conditions, dict) else {}
        changeable, change_fee = _parse_duffel_condition(conditions.get("change_before_departure"))
        refundable, refund_fee = _parse_duffel_condition(conditions.get("refund_before_departure"))
        extra = {
            "baggage": self._baggage_info(slices),
            "baggage_detail": self._baggage_detail(slices),
            "seat_detail": self._seat_detail(offer),
            "refund_change": {
                "changeable": changeable,
                "refundable": refundable,
                "change_fee": change_fee,
                "refund_fee": refund_fee,
            },
            "changeable": changeable,
            "refundable": refundable,
        }

        return {
            "price": price,
            "currency": str(currency),
            "segments": segments,
            "layovers": layovers,
            "flight_nos": flight_nos,
            "flight_combo": "+".join(flight_nos),
            "airlines": airlines,
            "airline": airlines[0] if airlines else "",
            "airline_summary": " / ".join(airlines),
            "route_summary": " → ".join(
                [segments[0]["dep_airport"]]
                + [segment["arr_airport"] for segment in segments]
            ),
            "total_duration_min": total_duration_min,
            "total_hours": round(total_duration_min / 60, 1),
            "duration_hours": round(total_duration_min / 60, 2),
            "stops": len(segments) - 1,
            "stopovers": len(segments) - 1,
            "stopover_city": segments[0]["arr_airport"] if len(segments) > 1 else None,
            "layover_summary": (
                "、".join(
                    f"{layover['city']}等{layover['wait_minutes'] // 60}h{layover['wait_minutes'] % 60}m"
                    for layover in layovers
                )
                if layovers
                else "直飞"
            ),
            "extra": extra,
            "source": self.name,
            "data_source": self.name,
            "cabin_class": cabin_class,
        }

    def _baggage_info(self, slices: list[dict]) -> list[dict]:
        baggage = []
        for offer_slice in _dict_items(slices):
            for segment in _dict_items(offer_slice.get("segments")):
                for passenger in _dict_items(segment.get("passengers")):
                    if not isinstance(passenger.get("baggages"), list):
                        continue
                    for bag in passenger.get("baggages") or []:
                        if not isinstance(bag, dict):
                            continue
                        allowance = bag.get("quantity")
                        if allowance is None:
                            allowance = bag.get("weight")
                        is_free = _duffel_positive_allowance(allowance)
                        # Raw typed entries are also consumed directly, without baggage_detail.
                        if (bag.get("type") in ("checked", "carry_on") and not is_free
                                and not (isinstance(allowance, (int, float))
                                         and not isinstance(allowance, bool) and allowance == 0)):
                            is_free = None
                        baggage.append(
                            {
                                "type": bag.get("type", ""),
                                "quantity": bag.get("quantity", 0),
                                "weight": bag.get("weight"),
                                "weight_unit": bag.get("weight_unit"),
                                "is_free": is_free,
                            }
                        )
        return baggage

    def _baggage_detail(self, slices: list[dict]) -> dict:
        segments = [seg for sl in slices or [] if isinstance(sl, dict)
                    for seg in sl.get("segments") or [] if isinstance(seg, dict)]
        baggages_observed = bool(segments) and all(
            seg.get("passengers") and all(
                isinstance(p, dict) and isinstance(p.get("baggages"), list)
                for p in seg["passengers"]
            ) for seg in segments
        )
        detail = {}
        unknown = set()
        for segment in segments:
            for passenger in segment.get("passengers") or []:
                if not isinstance(passenger, dict) or not isinstance(passenger.get("baggages"), list):
                    continue
                for bag in passenger["baggages"]:
                    if not isinstance(bag, dict):
                        unknown.add("checked")
                        continue
                    kind = bag.get("type")
                    if kind not in ("checked", "carry_on"):
                        continue
                    qty = bag.get("quantity")
                    allowance = qty if qty is not None else bag.get("weight")
                    if _duffel_positive_allowance(allowance):
                        entry = detail.setdefault(kind, {"is_free": True, "weight_kg": None})
                        entry["quantity"] = qty if _duffel_positive_allowance(qty) else 0
                        weight = self._weight_kg(bag)
                        if weight is not None:
                            entry["weight_kg"] = weight
                    elif not (isinstance(allowance, (int, float))
                              and not isinstance(allowance, bool) and allowance == 0):
                        unknown.add(kind)

        # Only a complete passenger manifest can prove an absent allowance.
        for kind in ("checked", "carry_on"):
            if baggages_observed and kind not in detail and kind not in unknown:
                detail[kind] = {"quantity": 0, "weight_kg": None, "is_free": False}
        return detail

    @staticmethod
    def _weight_kg(bag: dict):
        weight = bag.get("weight")
        if not _duffel_positive_allowance(weight):
            return None

        unit = bag.get("weight_unit", "kg")
        if unit == "lb":
            return round(weight * 0.453592)
        return weight

    def _seat_detail(self, offer: dict) -> dict:
        seat_info = {
            "cabin_class": "economy",
            "seat_selectable": False,
            "seat_free": False,
            "seat_price": None,
            "seat_currency": None,
        }

        for offer_slice in _dict_items(offer.get("slices")):
            for segment in _dict_items(offer_slice.get("segments")):
                passengers = segment.get("passengers")
                first = passengers[0] if isinstance(passengers, list) and passengers else None
                passenger = first if isinstance(first, dict) else {}
                cabin = passenger.get("cabin_class")
                cabin_name = passenger.get("cabin_class_marketing_name", "")
                seat_info["cabin_class"] = cabin if isinstance(cabin, str) and cabin.strip() else "economy"
                if cabin_name:
                    seat_info["cabin_class_name"] = cabin_name

        for service in _dict_items(offer.get("available_services")):
            if service.get("type") != "seat":
                continue

            seat_info["seat_selectable"] = True
            amount = service.get("total_amount")
            price = _amount(amount)
            seat_info["seat_price"] = price
            seat_info["seat_currency"] = str(service.get("total_currency") or "CNY") if price is not None else None
            seat_info["seat_free"] = amount is None or amount == "" or price == 0

        return seat_info
