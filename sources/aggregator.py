"""Multi-source flight result aggregator."""

from __future__ import annotations

import copy
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import request_cache as _request_cache_mod
from flight_combo_utils import normalize_combo
from log_utils import safe_log
from serpapi_credentials import serpapi_key_available
from source_profiles import (
    get_source_profile,
    normalize_route_type,
    source_supports_cabin,
)
from request_cache import cache_key, cached_fetch
from sources.base import FlightSource

OPTIONAL_SOURCE_THRESHOLD = 8
TIME_FORMAT_CHECK_SAMPLE_LIMIT = 5

_time_format_check_state = {
    "scope": None,
    "count": 0,
    "seen_combos": set(),
}

CN_AIRPORTS = {
    "PVG",
    "SHA",
    "PEK",
    "PKX",
    "CAN",
    "SZX",
    "CTU",
    "TFU",
    "HGH",
    "NKG",
    "XIY",
    "CKG",
    "WUH",
    "CSX",
    "TAO",
    "XMN",
    "FOC",
    "KMG",
    "URC",
    "CGO",
    "TSN",
    "DLC",
    "SHE",
    "HRB",
    "SYX",
    "HAK",
}

GREATER_CHINA_AIRPORTS = {
    "HKG",
    "MFM",
    "TPE",
    "TSA",
    "KHH",
    "RMQ",
    "TNN",
    "HUN",
    "CYI",
    "MZG",
    "KNH",
}


class MissingRequestOutcome(RuntimeError):
    """Raised when an outcomes replay lacks the exact planned request."""


class DuplicateRequestOutcome(ValueError):
    """Raised when outcomes contain the same request key more than once."""


class InvalidRequestOutcomeStatus(ValueError):
    """Raised when replay receives a non-terminal request outcome."""


def _cache_reuse_label(collected_at, existing_label=None) -> str:
    if collected_at:
        try:
            parsed = datetime.fromisoformat(str(collected_at).strip().replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(timezone(timedelta(hours=8)))
            return f"缓存复用{parsed.strftime('%H:%M')}"
        except (ValueError, OverflowError):
            pass
    if isinstance(existing_label, str):
        if existing_label.startswith("实时采集"):
            return "缓存复用" + existing_label.removeprefix("实时采集")
        if existing_label.startswith("缓存复用"):
            return existing_label
    return "缓存复用"


def _aggregator_replay_cache_status(outcome) -> str:
    """Return the status a second in-round cache read would have observed.

    This does not redefine the collection terminal state. The factual state
    remains RequestOutcome.execution_status; this mapping only preserves the
    legacy aggregator replay view after removing its second cache read.
    """

    status = str(getattr(outcome, "execution_status", "") or "")
    if status in {"success", "reused"}:
        return "cache"
    if status == "empty":
        return "round_empty"
    if status == "failed":
        return "round_failed"
    if status == "skipped":
        return "skipped"
    raise InvalidRequestOutcomeStatus(
        f"unsupported RequestOutcome execution_status={status!r}"
    )



def _redact_api_key(text: str) -> str:
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer ***", text)
    return re.sub(
        r"(?i)\b(api_key|access_token|duffel_token|token|authorization|key)\s*=\s*[^\s,;&]+",
        r"\1=***", text,
    )


def _enrichment_status(cabin_statuses):
    states = set(cabin_statuses.values())
    if "success" in states:
        return "部分成功（仅用于行李退改信息）" if "failed" in states else "成功（仅用于行李退改信息）"
    if "failed" in states or not states:
        return "失败（行李退改信息不可用）"
    if "empty" in states:
        return "empty"
    return "not_configured" if "not_configured" in states else "skipped"


def _source_names(value: str | None) -> list[str]:
    return [
        source.strip().lower()
        for source in str(value or "").split("+")
        if source.strip()
    ]


def _append_sources(flight: dict, sources: list[str]) -> None:
    current_sources = _source_names(flight.get("data_source") or flight.get("source"))
    for source in sources:
        if source and source not in current_sources:
            current_sources.append(source)
    if current_sources:
        flight["data_source"] = "+".join(current_sources)


def _merge_booking_options(target: dict, source: dict) -> None:
    options = list(target.get("booking_options") or [])
    seen = {
        (option.get("platform"), option.get("url"), option.get("price"))
        for option in options
        if isinstance(option, dict)
    }
    for option in source.get("booking_options") or []:
        if not isinstance(option, dict):
            continue
        key = (option.get("platform"), option.get("url"), option.get("price"))
        if key not in seen:
            seen.add(key)
            options.append(option)
    if options:
        target["booking_options"] = options


def _non_empty(value) -> bool:
    return value not in (None, "", [], {})


def _segment_score(segments) -> int:
    score = 0
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        score += 1
        for key in (
            "flight_no",
            "flight_number",
            "airline",
            "aircraft",
            "airplane",
            "dep_airport",
            "departure_airport",
            "dep_time",
            "departure_time",
            "arr_airport",
            "arrival_airport",
            "arr_time",
            "arrival_time",
        ):
            if segment.get(key):
                score += 1
    return score


OFFER_PROOF_KEYS = frozenset({
    "baggage_applicability", "baggage_offer_matched", "quote_offer_id", "baggage_offer_id",
    "offer_id", "baggage_evidence_source", "baggage_enrichment_source",
    "refund_change_applicability", "refund_change_offer_matched", "refund_change_offer_id",
    "refund_change_evidence_source", "refund_change_enrichment_source", "applicable_to_current_quote",
})
BAGGAGE_EVIDENCE_KEYS = frozenset({
    "extra", "fare_rules", "has_baggage_info", "baggage", "baggage_detail", "baggage_services",
    "checked_baggage_fee", "checked_baggage_fee_spec", "extra_bag_price", "total_checked_baggage_fee",
})
REFUND_EVIDENCE_KEYS = frozenset({
    "refund_change", "changeable", "refundable", "change_allowed", "refund_allowed",
    "change_fee", "refund_fee", "refund", "change",
})


def _has_native_baggage_payload(flight):
    extra = flight.get("extra") or {}
    rules = (flight.get("fare_rules") or {}).get("baggage") or {}
    return (any(_non_empty(flight.get(key)) for key in BAGGAGE_EVIDENCE_KEYS - {"has_baggage_info", "extra", "fare_rules"})
            or any(_non_empty(extra.get(key)) for key in ("baggage", "baggage_detail", "baggage_services", "checked_baggage_fee_spec"))
            or rules.get("included") is not None or bool(rules.get("checked_pieces") or rules.get("checked_kg"))
            or rules.get("extra_bag_price") is not None)


def _unbound_baggage_copy(value):
    if isinstance(value, dict):
        return {key: _unbound_baggage_copy(item) for key, item in value.items() if key not in OFFER_PROOF_KEYS}
    if isinstance(value, list):
        return [_unbound_baggage_copy(item) for item in value]
    return copy.deepcopy(value)


def _mark_unbound_baggage(flight, source):
    if flight.get("baggage_offer_matched") is not True:
        flight["baggage_applicability"] = "flight_number_match_only"
        flight["baggage_offer_matched"] = False
        flight["baggage_enrichment_source"] = str(source or "unknown")
    if flight.get("refund_change_offer_matched") is not True:
        flight["refund_change_applicability"] = "flight_number_match_only"
        flight["refund_change_offer_matched"] = False
        flight["refund_change_enrichment_source"] = str(source or "unknown")


def _merge_flight_fields(target: dict, source: dict) -> dict:
    """Merge duplicate flight records without letting sparse lower-price rows erase details."""
    for key in ("segments", "layovers", "flights", "legs"):
        source_value = source.get(key)
        target_value = target.get(key)
        if key in ("segments", "flights", "legs"):
            if _segment_score(source_value) > _segment_score(target_value):
                target[key] = source_value
        elif len(source_value or []) > len(target_value or []):
            target[key] = source_value

    for key, value in source.items():
        if key in OFFER_PROOF_KEYS | {
            "price",
            "source",
            "data_source",
            "_source_raw_departure_time",
            "source_price_details",
            "booking_options",
            "reference_only",
            "reference_reason",
            "source_role",
            "data_quality",
        }:
            continue
        if not _non_empty(target.get(key)) and _non_empty(value):
            if key in BAGGAGE_EVIDENCE_KEYS or key in REFUND_EVIDENCE_KEYS:
                target[key] = _unbound_baggage_copy(value)
                _mark_unbound_baggage(target, source.get("price_source") or source.get("data_source") or source.get("source"))
            else:
                target[key] = copy.deepcopy(value)

    _merge_booking_options(target, source)
    target_collection = target.setdefault("source_collection", {})
    source_collection = source.get("source_collection") or {}
    if isinstance(target_collection, dict) and isinstance(source_collection, dict):
        target_collection.update(source_collection)
    for entry in source.get("source_price_details") or []:
        _append_source_price(target, entry.get("source"), entry.get("price"))
    return target


def _append_source_price(target: dict, source_name: str | None, price) -> None:
    try:
        value = float(price)
    except (TypeError, ValueError):
        return
    if value <= 0:
        return

    entries = list(target.get("source_price_details") or [])
    source_label = source_name or target.get("data_source") or target.get("source") or "unknown"
    for entry in entries:
        if entry.get("source") == source_label and float(entry.get("price") or 0) == value:
            return
    entries.append({"source": source_label, "price": value})
    target["source_price_details"] = entries


def _valid_price(value) -> bool:
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(price) and price > 0


def _source_status_is_failure(status) -> bool:
    text = str(status or "").lower()
    return text.startswith("failed") or text in {"error", "failure", "failed"}


def _source_result_error(result: dict, fallback: str = "返回失败") -> str:
    return str(
        (result or {}).get("error")
        or (result or {}).get("skipped_reason")
        or (result or {}).get("reason")
        or fallback
    )


def _source_raw_departure_time(flight: dict, source_name: str) -> str:
    traced = flight.get("_source_raw_departure_time")
    if traced not in (None, ""):
        return str(traced)

    if str(source_name or "").lower() == "juhe":
        raw = flight.get("raw") or {}
        if isinstance(raw, dict):
            value = raw.get("departureTime") or raw.get("departure_time")
            if value not in (None, ""):
                return str(value)

    segments = flight.get("segments") or []
    if segments and isinstance(segments[0], dict):
        value = segments[0].get("raw_dep_time") or segments[0].get("dep_time")
        if value not in (None, ""):
            return str(value)
    return str(flight.get("departure_time") or "")


def _flight_departure_time(flight: dict) -> str:
    segments = flight.get("segments") or []
    if segments and isinstance(segments[0], dict):
        value = segments[0].get("dep_time") or segments[0].get("departure_time")
        if value not in (None, ""):
            return str(value)
    return str(flight.get("departure_time") or "")


def _clock_for_time_trace(value) -> tuple[str, int | None]:
    text = str(value or "").strip()
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?:\s*([AP]M))?", text, re.IGNORECASE)
    if not match:
        return text or "-", None

    hour = int(match.group(1))
    minute = int(match.group(2))
    suffix = str(match.group(3) or "").upper()
    if suffix:
        hour_24 = hour % 12 + (12 if suffix == "PM" else 0)
        return f"{hour:02d}:{minute:02d} {suffix}", hour_24
    if hour > 23:
        return f"{hour:02d}:{minute:02d}", None
    return f"{hour:02d}:{minute:02d}", hour


def _time_format_trace_scope(owner) -> str:
    try:
        from observations_store import get_current_round

        round_id, _ = get_current_round()
    except Exception:
        round_id = None
    return str(round_id or f"aggregator-{id(owner)}")


def _log_time_format_checks(
    flights: list[dict],
    source_times_by_combo: dict[str, dict[str, str]],
    scope: str,
) -> None:
    if _time_format_check_state["scope"] != scope:
        _time_format_check_state["scope"] = scope
        _time_format_check_state["count"] = 0
        _time_format_check_state["seen_combos"] = set()

    candidates = []
    for flight in flights:
        key = _flight_key(flight)
        source_times = source_times_by_combo.get(key) or {}
        if not {"juhe", "hasdata"}.issubset(source_times):
            continue
        display_clock, display_hour = _clock_for_time_trace(_flight_departure_time(flight))
        if display_hour is None or not (display_hour < 6 or display_hour > 22):
            continue
        combo = normalize_combo(flight.get("flight_combo") or "")
        candidates.append((display_hour, combo, display_clock, source_times))

    for _, combo, display_clock, source_times in sorted(candidates):
        if _time_format_check_state["count"] >= TIME_FORMAT_CHECK_SAMPLE_LIMIT:
            break
        if combo in _time_format_check_state["seen_combos"]:
            continue
        juhe_clock, _ = _clock_for_time_trace(source_times.get("juhe"))
        hasdata_clock, _ = _clock_for_time_trace(source_times.get("hasdata"))
        safe_log(
            f"[时刻核对] combo={combo} juhe原始={juhe_clock} "
            f"hasdata原始={hasdata_clock} 入池显示={display_clock}"
        )
        _time_format_check_state["seen_combos"].add(combo)
        _time_format_check_state["count"] += 1


def _log_combo_normalization_once(
    raw_combo: str | None,
    normalized_combo: str,
    source_name: str,
    logged_sources: set[str],
) -> None:
    if not raw_combo or not normalized_combo or source_name in logged_sources:
        return
    raw_text = str(raw_combo)
    raw_compact = raw_text.replace(" ", "").upper()
    if "+" not in normalized_combo or raw_compact == normalized_combo:
        return
    logged_sources.add(source_name)
    safe_log(f"[\u53bb\u91cd\u6838\u5bf9] raw={raw_text} norm={normalized_combo} \u6e90={source_name}")


def _source_price_map(flight: dict) -> dict[str, float]:
    prices = {}
    for entry in flight.get("source_price_details") or []:
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "").lower()
        try:
            price = float(entry.get("price"))
        except (TypeError, ValueError):
            continue
        if source and price > 0:
            prices[source] = price
    return prices


MERGE_PRICE_STRATEGY = "global_min"
PRICE_GAP_DISCLOSE_PCT = 15.0


def _selected_price_source(flight: dict, prices: dict[str, float]) -> str:
    try:
        selected_price = float(flight.get("price"))
    except (TypeError, ValueError):
        return "unknown"

    matching_sources = [
        source
        for source, price in prices.items()
        if abs(float(price) - selected_price) < 0.01
    ]
    explicit_source = str(flight.get("price_source") or "").lower()
    if explicit_source in matching_sources:
        return explicit_source
    if len(matching_sources) == 1:
        return matching_sources[0]

    primary_source = str(flight.get("primary_source") or "").lower()
    if primary_source in matching_sources:
        return primary_source

    retained_sources = _source_names(flight.get("source"))
    for source in retained_sources:
        if source in matching_sources:
            return source
    return matching_sources[0] if matching_sources else "unknown"


def _log_dual_source_price_checks(flights: list[dict]) -> list[dict]:
    anomalies = []
    for flight in flights:
        sources = _source_names(flight.get("data_source") or flight.get("source"))
        if not {"hasdata", "juhe"}.issubset(set(sources)):
            continue
        combo = flight.get("flight_combo") or _flight_key(flight)
        safe_log(f"[\u53bb\u91cd\u6838\u5bf9] combo={combo} \u6765\u6e90={'+'.join(sources)}")
        prices = _source_price_map(flight)
        hasdata_price = prices.get("hasdata")
        juhe_price = prices.get("juhe")
        if not hasdata_price or not juhe_price:
            continue
        min_price = min(hasdata_price, juhe_price)
        diff_pct = abs(hasdata_price - juhe_price) / min_price * 100 if min_price else 0
        safe_log(
            f"[\u6e90\u4ef7\u5bf9\u6bd4] combo={combo} hasdata=CNY{hasdata_price:g} "
            f"juhe=CNY{juhe_price:g} \u5dee\u5f02%={diff_pct:.1f}"
        )
        try:
            selected_price_text = f"CNY{float(flight.get('price')):g}"
        except (TypeError, ValueError):
            selected_price_text = "unknown"
        selected_source = _selected_price_source(flight, prices)
        safe_log(
            f"[\u5408\u5e76\u9009\u4ef7] combo={combo} \u5165\u6c60\u4ef7={selected_price_text} "
            f"\u53d6\u81ea={selected_source} \u5019\u9009=hasdata:CNY{hasdata_price:g}/"
            f"juhe:CNY{juhe_price:g} \u89c4\u5219={MERGE_PRICE_STRATEGY}"
        )
        if diff_pct > PRICE_GAP_DISCLOSE_PCT:
            anomalies.append(
                {
                    "flight_combo": combo,
                    "min_price": min_price,
                    "max_price": max(hasdata_price, juhe_price),
                    "diff_pct": round(diff_pct, 1),
                    "price_source": selected_source,
                    "sources": [
                        {"source": "hasdata", "flight_combo": combo, "price": hasdata_price},
                        {"source": "juhe", "flight_combo": combo, "price": juhe_price},
                    ],
                }
            )
    return anomalies


def _normalize_cabin_classes(cabin_classes) -> list[str]:
    if not cabin_classes:
        return ["economy"]
    if isinstance(cabin_classes, str):
        return [cabin_classes]
    return list(cabin_classes)


def _flight_key(flight: dict) -> str:
    combo = normalize_combo(flight.get("flight_combo", ""))
    cabin_class = flight.get("cabin_class") or "economy"
    return f"{combo}::{cabin_class}"


def is_domestic_route(origin: str, dest: str) -> bool:
    return str(origin or "").upper() in CN_AIRPORTS and str(dest or "").upper() in CN_AIRPORTS


def classify_route_with_rule(origin: str, dest: str) -> tuple[str, str]:
    origin_code = str(origin or "").upper()
    dest_code = str(dest or "").upper()
    origin_cn = origin_code in CN_AIRPORTS
    dest_cn = dest_code in CN_AIRPORTS
    origin_gc = origin_code in GREATER_CHINA_AIRPORTS
    dest_gc = dest_code in GREATER_CHINA_AIRPORTS
    if origin_cn and dest_cn:
        return "domestic", "both_mainland_cn"
    if (origin_cn or dest_cn) and (origin_gc or dest_gc):
        return "greater_china", "mainland_to_hk_mo_tw"
    if origin_gc and dest_gc:
        return "greater_china", "hk_mo_tw_internal"
    return "international", "default_international"


def classify_route(origin: str, dest: str) -> str:
    return classify_route_with_rule(origin, dest)[0]


def route_type_for_with_rule(origin: str, dest: str, route_type: str | None = None) -> tuple[str, str]:
    inferred_type, inferred_rule = classify_route_with_rule(origin, dest)
    explicit = normalize_route_type(route_type)
    if explicit and explicit != inferred_type:
        safe_log(
            "[路由分类修正] "
            f"origin={origin} dest={dest} 忽略冲突显式值={explicit} "
            f"采用IATA分类={inferred_type}"
        )
    return inferred_type, inferred_rule


def route_type_for(origin: str, dest: str, route_type: str | None = None) -> str:
    return route_type_for_with_rule(origin, dest, route_type)[0]


def _source_name(source) -> str:
    return str(getattr(source, "name", type(source).__name__)).lower()


def _profile_source_specs(route_type: str) -> list[dict]:
    return list((get_source_profile(route_type) or {}).get("sources") or [])


def _profile_query(route_type: str) -> dict:
    return dict((get_source_profile(route_type) or {}).get("query") or {})


def _search_source_names(route_type: str) -> list[str]:
    return [
        str(item.get("name") or "").lower()
        for item in _profile_source_specs(route_type)
        if item.get("role") != "enrichment"
    ]


def _enrichment_source_names(route_type: str) -> list[str]:
    return [
        str(item.get("name") or "").lower()
        for item in _profile_source_specs(route_type)
        if item.get("role") == "enrichment"
    ]


def _apply_source_spec(source: FlightSource, spec: dict, route_type: str) -> FlightSource:
    source.role = spec.get("role") or "reference"
    source.weight = float(spec.get("weight") or 0)
    source.query_overrides = _profile_query(route_type)
    source.route_type = route_type
    if spec.get("cabins"):
        source.supported_cabins = frozenset(
            str(item or "economy").strip().lower() for item in spec["cabins"]
        )
    return source


def _apply_route_source_roles(sources: list[FlightSource], route_type: str) -> list[FlightSource]:
    specs = {
        str(item.get("name") or "").lower(): item
        for item in _profile_source_specs(route_type)
    }
    ordered = []
    for name in _search_source_names(route_type):
        for source in sources:
            if _source_name(source) == name and name in specs:
                ordered.append(_apply_source_spec(source, specs[name], route_type))
                break
    return ordered


def _instantiate_source(source_name: str):
    source_name = str(source_name or "").lower()
    try:
        if source_name == "juhe" and os.environ.get("JUHE_FLIGHT_KEY"):
            from sources.juhe_source import JuheSource

            return JuheSource()
        if source_name == "serpapi":
            if not serpapi_key_available():
                safe_log("[source-profile] skip serpapi: 缺少受支持的密钥变量")
                return None
            from sources.serpapi_source import SerpAPISource

            return SerpAPISource()
        if source_name == "hasdata" and os.environ.get("HASDATA_KEY"):
            from sources.hasdata_source import HasDataSource

            return HasDataSource()
        if source_name == "duffel" and os.environ.get("DUFFEL_TOKEN"):
            from sources.duffel_source import DuffelSource

            return DuffelSource()
        if source_name == "searchapi" and os.environ.get("SEARCHAPI_KEY"):
            from sources.searchapi_source import SearchAPISource

            return SearchAPISource()
        if source_name == "travelpayouts" and os.environ.get("TRAVELPAYOUTS_TOKEN"):
            from sources.travelpayouts_source import TravelpayoutsSource

            return TravelpayoutsSource()
        if source_name == "skyscanner" and os.environ.get("RAPIDAPI_KEY"):
            from sources.skyscanner_source import SkyscannerSource

            return SkyscannerSource()
    except Exception as exc:
        safe_log(f"[source-profile] skip {source_name}: {exc}")
    return None


def _flight_primary_priority(flight: dict, is_domestic: bool) -> tuple[int, float]:
    sources = set(_source_names(flight.get("data_source") or flight.get("source")))
    role = str(flight.get("source_role") or "").lower()
    weight = float(flight.get("source_weight") or 0)
    if is_domestic:
        if "juhe" in sources:
            return (0, -weight)
        if role == "cross_check":
            return (1, -weight)
        return (2, -weight)
    google_sources = {"serpapi", "searchapi", "hasdata"}
    if sources & google_sources:
        return (0, -weight)
    if role == "primary":
        return (1, -weight)
    return (2, -weight)


def _should_replace_flight(current: dict, incoming: dict, is_domestic: bool) -> bool:
    if MERGE_PRICE_STRATEGY == "global_min":
        try:
            return float(incoming.get("price")) < float(current.get("price"))
        except (TypeError, ValueError):
            return False

    current_priority = _flight_primary_priority(current, is_domestic)
    incoming_priority = _flight_primary_priority(incoming, is_domestic)
    if incoming_priority != current_priority:
        return incoming_priority < current_priority
    try:
        return float(incoming.get("price")) < float(current.get("price"))
    except (TypeError, ValueError):
        return False


def _primary_source_for_sources(sources: list[str], is_domestic: bool) -> str:
    normalized = [str(source or "").lower() for source in sources if source]
    if is_domestic and "juhe" in normalized:
        return "juhe"
    for source in ("hasdata", "serpapi", "searchapi", "juhe"):
        if source in normalized:
            return source
    return normalized[0] if normalized else ""


def build_default_sources(
    origin: str | None = None,
    dest: str | None = None,
    route_type: str | None = None,
) -> tuple[list[FlightSource], list[FlightSource]]:
    """Build search sources and enrichment sources separately."""
    search_sources = []
    enrichment_sources = []
    resolved_route_type = None
    route_rule = "fallback"
    if origin and dest:
        resolved_route_type, route_rule = route_type_for_with_rule(origin, dest, route_type)
    else:
        resolved_route_type = normalize_route_type(route_type)
        route_rule = "explicit" if resolved_route_type else "fallback"

    if resolved_route_type:
        if origin and dest:
            safe_log(f"[\u8def\u7531\u5206\u7c7b] origin={origin} dest={dest} route_type={resolved_route_type} \u547d\u4e2d\u89c4\u5219={route_rule}")
        profile = get_source_profile(resolved_route_type)
        specs = list(profile.get("sources") or [])
        for spec in specs:
            source = _instantiate_source(spec.get("name"))
            if source is None:
                continue
            source = _apply_source_spec(source, spec, resolved_route_type)
            if spec.get("role") == "enrichment":
                enrichment_sources.append(source)
            else:
                search_sources.append(source)
        safe_log(
            f"[源策略] {resolved_route_type} 启用: "
            f"{[(source.name, source.role) for source in search_sources + enrichment_sources]}"
        )
        return search_sources, enrichment_sources

    # Backward-compatible fallback for callers that have not supplied route context.
    if os.environ.get("JUHE_FLIGHT_KEY"):
        from sources.juhe_source import JuheSource

        search_sources.append(JuheSource())

    if serpapi_key_available():
        from sources.serpapi_source import SerpAPISource

        search_sources.append(SerpAPISource())

    if os.environ.get("SEARCHAPI_KEY"):
        from sources.searchapi_source import SearchAPISource

        search_sources.append(SearchAPISource())

    if os.environ.get("HASDATA_KEY"):
        from sources.hasdata_source import HasDataSource

        search_sources.append(HasDataSource())

    if os.environ.get("TRAVELPAYOUTS_TOKEN"):
        from sources.travelpayouts_source import TravelpayoutsSource

        search_sources.append(TravelpayoutsSource())

    if os.environ.get("RAPIDAPI_KEY"):
        from sources.skyscanner_source import SkyscannerSource

        search_sources.append(SkyscannerSource())

    if os.environ.get("DUFFEL_TOKEN"):
        from sources.duffel_source import DuffelSource

        enrichment_sources.append(DuffelSource())

    return search_sources, enrichment_sources


def _validate_raw_empty_schema(source_name, result, *, has_usable_flights=False):
    if not isinstance(result, dict):
        return False
    raw = result.get("raw")
    if not isinstance(raw, dict) or "error" in raw or result.get("error"):
        return False
    priced = has_usable_flights and result.get("source_status") in {"success", "cache"}
    if not priced and (not raw or result.get("reason") == "HTTP成功但无有效方案"):
        return False
    source_name = str(source_name).lower()
    if source_name == "juhe":
        value = raw.get("result")
        keys = ("flightInfo", "list", "flights", "data", "items")
        if "data" in raw and raw["data"] is not None and not isinstance(raw["data"], list):
            return False
        if value is not None and not isinstance(value, (dict, list)):
            return False
        nested = [value[key] for key in keys if key in value] if isinstance(value, dict) else []
        if any(v is not None and not isinstance(v, list) for v in nested):
            return False
        if priced:
            return True
        success_codes = {"error_code": {"0"}, "resultcode": {"0", "200"}}
        codes = [(key, raw[key]) for key in success_codes if key in raw]
        if not codes or not all(type(v) in (int, str) and str(v) in success_codes[key] for key, v in codes):
            return False
        if isinstance(value, dict):
            return any(isinstance(v, list) for v in nested) and all(v is None or v == [] for v in nested)
        return value == [] or (value is None and raw.get("data") == [])
    if source_name in {"serpapi", "searchapi", "hasdata"}:
        keys = ("best_flights", "other_flights")
        if source_name == "hasdata":
            keys += ("bestFlights", "otherFlights")
        containers = [raw[key] for key in keys if key in raw]
        if any(not isinstance(value, list) for value in containers):
            return False
        metadata = raw.get("search_metadata")
        if source_name != "hasdata" and metadata is not None and not isinstance(metadata, dict):
            return False
        if priced:
            return True
        if (source_name != "hasdata" and isinstance(metadata, dict) and "status" in metadata
                and str(metadata["status"]).lower() != "success"):
            return False
        return bool(containers) and all(not value for value in containers)
    if source_name == "travelpayouts":
        value = raw.get("data")
        if priced:
            return "data" not in raw or isinstance(value, (dict, list))
        return raw.get("success") is True and (value == [] or value == {})
    return bool(priced)


class FlightAggregator:
    def __init__(
        self,
        search_sources: list[FlightSource],
        enrichment_sources: list[FlightSource] | None = None,
        route_type: str | None = None,
    ):
        self.search_sources = search_sources
        self.enrichment_sources = enrichment_sources or []
        self.route_type = normalize_route_type(route_type)
        self._reset_last_call_state(None)

    def _reset_last_call_state(self, call_scope):
        self.last_call_scope = call_scope
        self.last_call_snapshot = None
        self.last_request_cache_status = None
        self.last_source_errors = []
        self.last_fetch_evidence_units = []
        self.last_source_stats = {}
        self.last_collection_freshness = []
        self.last_raw_by_source = {}
        self.last_price_insights = {}
        self.last_collected_at = None
        self.last_airport_coverage = {}
        self.last_outcome_reads = 0

    def _call_scope(self, origin, destination, depart_date, cabins, passengers, entrypoint):
        return dict(origin=origin, destination=destination, depart_date=depart_date,
                    cabins=list(_normalize_cabin_classes(cabins)), passengers=copy.deepcopy(passengers),
                    entrypoint=entrypoint, call_id=uuid4().hex)

    def collect(
        self,
        origin: str,
        dest: str,
        date_str: str,
        target_combo: str | None = None,
        cabin_classes=None,
        route_type: str | None = None,
        passengers: dict | None = None,
        force_fresh: bool = False,
        request_reason: str | None = None,
        panel_only: bool | None = None,
    ) -> dict | None:
        self._reset_last_call_state(None)
        self.last_call_scope = self._call_scope(origin, dest, date_str, cabin_classes, passengers, "collect")

        def resolve_source_result(source, cabin_class, *, include_cache_status):
            return self._resolve_from_cache(
                source,
                origin,
                dest,
                date_str,
                passengers,
                cabin_class,
                include_cache_status=include_cache_status,
                force_fresh=force_fresh,
                request_reason=request_reason,
                panel_only=panel_only,
            )

        return self._collect_with_resolver(
            origin,
            dest,
            date_str,
            target_combo=target_combo,
            cabin_classes=cabin_classes,
            route_type=route_type,
            passengers=passengers,
            resolve_source_result=resolve_source_result,
            allow_source_injection=True,
        )

    def collect_from_outcomes(
        self,
        origin: str,
        dest: str,
        date_str: str,
        outcomes,
        *,
        cabin_classes=None,
        route_type: str | None = None,
        passengers: dict | None = None,
        target_combo: str | None = None,
    ) -> dict | None:
        self._reset_last_call_state(None)
        self.last_call_scope = self._call_scope(origin, dest, date_str, cabin_classes, passengers, "collect_from_outcomes")
        outcomes_by_key = {}
        for outcome in outcomes:
            outcome_key = tuple(outcome.request_key)
            if outcome_key in outcomes_by_key:
                raise DuplicateRequestOutcome(
                    "duplicate RequestOutcome "
                    f"source={outcome_key[0]} route={outcome_key[1]}->{outcome_key[2]} "
                    f"date={outcome_key[3]} cabin={outcome_key[5]}"
                )
            outcomes_by_key[outcome_key] = outcome

        outcome_reads = 0

        def resolve_source_result(source, cabin_class, *, include_cache_status):
            nonlocal outcome_reads
            request_key = cache_key(
                source,
                origin,
                dest,
                date_str,
                passengers,
                cabin_class,
            )
            outcome = outcomes_by_key.get(request_key)
            if outcome is None:
                raise MissingRequestOutcome(
                    "missing RequestOutcome "
                    f"source={request_key[0]} route={request_key[1]}->{request_key[2]} "
                    f"date={request_key[3]} cabin={request_key[5]}"
                )
            outcome_reads += 1
            replay_status = _aggregator_replay_cache_status(outcome)
            if include_cache_status:
                return (
                    outcome.result, replay_status, getattr(outcome, "reuse_kind", None),
                    str(getattr(outcome, "execution_status", "") or "") == "success",
                )
            return copy.deepcopy(outcome.result)

        try:
            return self._collect_with_resolver(
                origin,
                dest,
                date_str,
                target_combo=target_combo,
                cabin_classes=cabin_classes,
                route_type=route_type,
                passengers=passengers,
                resolve_source_result=resolve_source_result,
                allow_source_injection=False,
            )
        finally:
            self.last_outcome_reads = outcome_reads

    @staticmethod
    def _resolve_from_cache(
        source,
        origin: str,
        dest: str,
        date_str: str,
        passengers,
        cabin_class: str,
        *,
        include_cache_status: bool,
        force_fresh: bool,
        request_reason: str | None,
        panel_only: bool | None = None,
    ):
        return cached_fetch(
            source,
            origin,
            dest,
            date_str,
            passengers,
            cabin_class,
            ttl_seconds=15 * 60,
            force_fresh=force_fresh,
            include_cache_status=include_cache_status,
            include_cache_details=include_cache_status,
            request_reason=request_reason,
            **({"panel_only": panel_only} if panel_only is not None else {}),
        )

    def _collect_with_resolver(
        self,
        origin: str,
        dest: str,
        date_str: str,
        *,
        target_combo: str | None = None,
        cabin_classes=None,
        route_type: str | None = None,
        passengers: dict | None = None,
        resolve_source_result,
        allow_source_injection: bool,
    ) -> dict | None:
        run_collected_at = datetime.now().isoformat(timespec="seconds")
        cabin_classes = _normalize_cabin_classes(cabin_classes)
        source_stats = {}
        all_flights = []
        successful_results = []
        source_errors = []
        collection_freshness = []
        fetch_evidence_units = []
        price_insights = None
        raw_by_source = {}
        request_cache_statuses = []
        resolved_route_type, route_rule = route_type_for_with_rule(
            origin, dest, route_type or self.route_type
        )
        search_sources = self._ordered_search_sources(
            origin,
            dest,
            resolved_route_type,
            allow_source_injection=allow_source_injection,
        )
        domestic_route = resolved_route_type == "domestic"
        safe_log(f"[\u8def\u7531\u5206\u7c7b] origin={origin} dest={dest} route_type={resolved_route_type} \u547d\u4e2d\u89c4\u5219={route_rule}")
        safe_log(f"[source-route] {origin}->{dest} route_type={resolved_route_type}")
        safe_log(
            "[source-route] enabled sources: "
            + str([getattr(source, "name", type(source).__name__) for source in search_sources])
        )
        combo_normalization_logged_sources: set[str] = set()

        for source in search_sources:
            applicable_cabins = [
                cabin for cabin in cabin_classes if source_supports_cabin(source, cabin)
            ]
            if not applicable_cabins:
                continue
            source_name = getattr(source, "name", type(source).__name__)
            source_role = getattr(source, "role", None) or (
                "reference" if str(source_name).lower() == "travelpayouts" else "search"
            )
            source_weight = float(getattr(source, "weight", 0) or 0)
            source_optional = len(all_flights) >= OPTIONAL_SOURCE_THRESHOLD
            source_count = 0
            source_succeeded = False
            source_statuses = []
            cabin_counts = {}

            for cabin_class in applicable_cabins:
                try:
                    cached_response = resolve_source_result(
                        source,
                        cabin_class,
                        include_cache_status=True,
                    )
                    reuse_kind = None
                    from_live_outcome = False
                    if isinstance(cached_response, tuple) and len(cached_response) == 4:
                        result, request_cache_status, reuse_kind, from_live_outcome = cached_response
                    elif isinstance(cached_response, tuple) and len(cached_response) == 3:
                        result, request_cache_status, reuse_kind = cached_response
                    elif isinstance(cached_response, tuple) and len(cached_response) == 2:
                        result, request_cache_status = cached_response
                    else:
                        result = cached_response
                        request_cache_status = "unknown"
                    if isinstance(result, dict):
                        result = copy.deepcopy(result)
                    # 本轮池也可能装入了跨轮旧报价，只有本轮实际发出请求才保留实采标记。
                    request_key = cache_key(source, origin, dest, date_str, passengers, cabin_class)
                    fetched_live_this_round = bool(
                        _request_cache_mod._current_stats_round_id
                        and request_key in _request_cache_mod._actual_request_keys_this_round
                    )
                    raw_state = str(result.get("collection_state") or "").strip().lower()
                    is_cache_reuse = reuse_kind in {"persistent_cache", "internal_source_cache"} or (
                        request_cache_status == "cache" and not fetched_live_this_round and (
                            (reuse_kind == "in_round_cache"
                             and raw_state not in {"panel_reused", "panel_missing", "quota_protected"})
                            or (reuse_kind is None and not from_live_outcome and raw_state in {"fresh", "realtime"})
                        )
                    )
                    request_cache_statuses.append(request_cache_status)
                    collection_state = str(
                        result.get("collection_state")
                        or (
                            "fresh"
                            if request_cache_status == "fresh"
                            else "cache_reused"
                            if request_cache_status == "cache"
                            else "panel_reused"
                            if request_cache_status == "panel"
                            else request_cache_status
                        )
                        or "unknown"
                    )
                    source_status = result.get("source_status")
                    raw_flights = result.get("flights", []) or []
                    source_collected_at = result.get("collected_at") or min(
                        (f["collected_at"] for f in raw_flights if isinstance(f, dict) and f.get("collected_at")),
                        default=None,
                    )
                    if is_cache_reuse:
                        collection_state = "cache_reused"
                        result["collection_state"] = collection_state
                        result["collection_label"] = _cache_reuse_label(source_collected_at, result.get("collection_label"))
                    if (not source_collected_at and collection_state == "fresh"
                            and request_cache_status not in {"cache", "panel", "round_empty"}
                            and source_status in {"success", "empty"}):
                        source_collected_at = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
                    collection_freshness.append(
                        {
                            "source": str(source_name).lower(),
                            "cabin_class": cabin_class,
                            "state": collection_state,
                            "label": result.get("collection_label"),
                            "collected_at": source_collected_at,
                            "origin": origin,
                            "destination": dest,
                            "depart_date": date_str,
                        }
                    )
                    unit = {field: result.get(field) for field in (
                        "evidence_qualified", "observed_at_utc", "observation_round_id", "fetch_event_id",
                        "panel_snapshot_written", "evidence_unqualified_reason",
                    )}
                    unit.update(source=str(source_name).lower(), origin_airport=origin, dest_airport=dest,
                                depart_date=date_str, cabin_class=cabin_class, source_status=source_status,
                                role=source_role, weight=source_weight)
                    if is_cache_reuse:
                        unit["collection_label"] = result["collection_label"]
                    fetch_evidence_units.append(unit)
                    if source_status:
                        source_statuses.append(source_status)
                    flights = [
                        flight for flight in raw_flights
                        if isinstance(flight, dict) and _valid_price(flight.get("price"))
                        and normalize_combo(flight.get("flight_combo") or flight.get("flight_no"))
                    ]
                    raw_result_count = result.get("raw_result_count", len(raw_flights))
                    if raw_flights and raw_result_count in (None, 0):
                        raw_result_count = len(raw_flights)
                    unit.update(
                        raw_result_count=raw_result_count,
                        raw_flight_count=result.get("raw_flight_count", len(raw_flights)),
                        valid_flight_count=len(flights),
                        raw_schema_valid=_validate_raw_empty_schema(source_name, result, has_usable_flights=bool(flights)),
                        collection_state=collection_state, collected_at=source_collected_at,
                        reason=result.get("reason"), skipped_reason=result.get("skipped_reason"),
                        error=result.get("error"), is_enrichment=False,
                    )
                    safe_log(
                        f"[价格检查] {source_name} {cabin_class} 有效价格航班: "
                        f"{len(flights)}/{len(raw_flights)}"
                    )

                    if source_status == "not_configured" or str(source_status or "").startswith(
                        "skipped"
                    ):
                        cabin_counts[cabin_class] = 0
                        raw_by_source[f"{source_name}:{cabin_class}"] = result.get("raw")
                        safe_log(f"[{source_name}] {cabin_class} skipped: {source_status}")
                        continue
                    if _source_status_is_failure(source_status):
                        cabin_counts[cabin_class] = 0
                        raw_by_source[f"{source_name}:{cabin_class}"] = result.get("raw")
                        error = _redact_api_key(_source_result_error(result))
                        source_error = {
                            "source": source_name,
                            "cabin_class": cabin_class,
                            "error": error,
                        }
                        for metadata_key in (
                            "error_type",
                            "errno",
                            "path",
                            "retry_count",
                        ):
                            if result.get(metadata_key) is not None:
                                source_error[metadata_key] = result.get(metadata_key)
                        source_errors.append(source_error)
                        safe_log(f"[{source_name}] {cabin_class} 失败：{error}")
                        continue

                    for flight in flights:
                        if is_cache_reuse:
                            flight["collection_state"] = collection_state
                            flight["collection_label"] = result["collection_label"]
                        flight["collected_at"] = (
                            flight.get("collected_at")
                            or source_collected_at
                            or run_collected_at
                        )
                        if not flight.get("source"):
                            flight["source"] = source_name
                        if not flight.get("data_source"):
                            flight["data_source"] = source_name
                        flight.setdefault("source_collection", {})[
                            str(source_name).lower()
                        ] = {
                            "state": collection_state,
                            "label": result.get("collection_label"),
                            "collected_at": flight.get("collected_at"),
                            **unit,
                        }
                        raw_combo = flight.get("flight_combo") or flight.get("flight_no")
                        normalized_combo = normalize_combo(raw_combo)
                        if normalized_combo:
                            if raw_combo and str(raw_combo) != normalized_combo:
                                flight.setdefault("raw_flight_combo", str(raw_combo))
                            _log_combo_normalization_once(
                                str(raw_combo or ""),
                                normalized_combo,
                                str(source_name).lower(),
                                combo_normalization_logged_sources,
                            )
                            flight["flight_combo"] = normalized_combo
                        flight["cabin_class"] = flight.get("cabin_class") or cabin_class
                        flight["source_role"] = flight.get("source_role") or source_role
                        flight["source_weight"] = flight.get("source_weight") or source_weight
                        flight["route_type"] = resolved_route_type
                        if source_role in {"primary", "business_primary"}:
                            flight["primary_source"] = source_name
                        if source_role == "reference":
                            flight["reference_only"] = True
                            flight["reference_reason"] = (
                                flight.get("reference_reason")
                                or "Travelpayouts仅提供缓存价格，缺少航段时间和机型"
                            )

                    source_count += len(flights)
                    cabin_counts[cabin_class] = len(flights)
                    source_succeeded = source_succeeded or bool(flights)
                    all_flights.extend(flights)
                    successful_results.append(
                        {
                            **result,
                            "source": source_name,
                            "flights": flights,
                        }
                    )
                    raw_by_source[f"{source_name}:{cabin_class}"] = result.get("raw")
                    safe_log(
                        f"[{source_name}] {cabin_class} 成功，返回 {len(flights)} 个方案"
                    )

                    if not price_insights and result.get("price_insights"):
                        price_insights = result["price_insights"]

                except (MissingRequestOutcome, InvalidRequestOutcomeStatus):
                    raise
                except Exception as exc:
                    error = _redact_api_key(str(exc))
                    fetch_evidence_units.append(dict(
                        source=str(source_name).lower(), origin_airport=origin, dest_airport=dest,
                        depart_date=date_str, cabin_class=cabin_class, source_status="failed",
                        role=source_role, weight=source_weight, raw_result_count=None,
                        raw_flight_count=None, valid_flight_count=0, raw_schema_valid=False,
                        collection_state="failed", collected_at=None, reason=error,
                        skipped_reason=None, error=error, is_enrichment=False,
                    ))
                    if not source_optional:
                        source_errors.append(
                            {
                                "source": source_name,
                                "cabin_class": cabin_class,
                                "error": error,
                            }
                        )
                    status_label = "可选失败" if source_optional else "失败"
                    safe_log(f"[{source_name}] {cabin_class} {status_label}：{error}")

            if source_succeeded:
                status = "成功"
            elif "not_configured" in source_statuses:
                status = "not_configured"
            elif any(str(value).startswith("skipped") for value in source_statuses):
                status = "skipped"
            elif any(_source_status_is_failure(value) for value in source_statuses):
                status = "失败"
            elif "empty" in source_statuses:
                status = "empty"
            elif "cache" in source_statuses or "success" in source_statuses:
                status = "empty"
            elif source_optional:
                status = "可选失败"
            else:
                status = "失败"

            source_stats[source_name] = {
                "count": source_count,
                "cabin_counts": cabin_counts,
                "status": status,
                "optional": source_optional,
                "role": source_role,
                "weight": source_weight,
                "route_type": resolved_route_type,
                "collection": [
                    item
                    for item in collection_freshness
                    if item.get("source") == str(source_name).lower()
                ],
            }

        total_raw = len(all_flights)
        seen = {}
        native_baggage_by_combo = {}
        sources_by_combo = {}
        source_times_by_combo = {}
        for flight in all_flights:
            if not _valid_price(flight.get("price")):
                continue
            combo = flight.get("flight_combo", "")
            if not combo:
                continue

            normalized_combo = _flight_key(flight)
            source_name = flight.get("data_source") or flight.get("source")
            new_sources = _source_names(source_name)
            raw_departure_time = _source_raw_departure_time(flight, str(source_name or ""))
            if raw_departure_time:
                time_sources = source_times_by_combo.setdefault(normalized_combo, {})
                for source in new_sources:
                    if source in {"juhe", "hasdata"}:
                        time_sources[source] = raw_departure_time
            candidate_price_source = (
                str(flight.get("price_source") or "").lower()
                or (new_sources[0] if new_sources else "unknown")
            )
            sources_by_combo.setdefault(normalized_combo, [])
            for source in new_sources:
                if source not in sources_by_combo[normalized_combo]:
                    sources_by_combo[normalized_combo].append(source)

            current_flight = seen.get(normalized_combo, {})
            if normalized_combo not in seen or _should_replace_flight(current_flight, flight, domestic_route):
                previous = seen.get(normalized_combo)
                native_baggage_by_combo[normalized_combo] = _has_native_baggage_payload(flight)
                seen[normalized_combo] = copy.deepcopy(flight)
                seen[normalized_combo]["price_source"] = candidate_price_source
                _append_source_price(seen[normalized_combo], source_name, flight.get("price"))
                if previous:
                    _merge_flight_fields(seen[normalized_combo], previous)
            else:
                _merge_flight_fields(seen[normalized_combo], flight)
                _append_source_price(seen[normalized_combo], source_name, flight.get("price"))
            _append_sources(seen[normalized_combo], sources_by_combo[normalized_combo])

        unique_flights = list(seen.values())
        for flight in unique_flights:
            flight["collected_at"] = flight.get("collected_at") or run_collected_at
            normalized_combo = _flight_key(flight)
            sources = sources_by_combo.get(normalized_combo, [])
            if sources:
                flight["data_source"] = "+".join(sources)
                flight["primary_source"] = flight.get("primary_source") or _primary_source_for_sources(
                    sources, domestic_route
                )

        _log_time_format_checks(
            unique_flights,
            source_times_by_combo,
            _time_format_trace_scope(self),
        )
        for flight in unique_flights:
            flight.pop("_source_raw_departure_time", None)

        unique_flights = sorted(
            unique_flights, key=lambda flight: float(flight.get("price") or 99999)
        )
        dual_source_price_anomalies = _log_dual_source_price_checks(unique_flights)

        enrichment_data = {}
        if not unique_flights and self.enrichment_sources:
            safe_log("[enrichment跳过] 原因=无列表候选")
        for source in self.enrichment_sources:
            if not unique_flights:
                break
            source_name = getattr(source, "name", type(source).__name__)
            applicable_cabins = [
                cabin for cabin in cabin_classes if source_supports_cabin(source, cabin)
            ]
            if not applicable_cabins:
                continue
            enrichment_count = 0
            cabin_counts = {}
            cabin_statuses = {}
            invalid_offer_count = 0

            for cabin_class in applicable_cabins:
                cabin_counts[cabin_class] = 0
                try:
                    result = resolve_source_result(
                        source,
                        cabin_class,
                        include_cache_status=False,
                    )
                    if not isinstance(result, dict):
                        raise ValueError("富化源响应不是字典")
                    status = str(result.get("source_status") or "").strip().lower()
                    invalid_offer_count += int(result.get("invalid_offer_count") or 0)
                    if status == "not_configured" or status.startswith("skipped"):
                        cabin_statuses[cabin_class] = "not_configured" if status == "not_configured" else "skipped"
                        safe_log(f"[{source_name}] {cabin_class} skipped: {status}")
                        continue
                    if _source_status_is_failure(status) or result.get("error"):
                        cabin_statuses[cabin_class] = "failed"
                        error = _redact_api_key(_source_result_error(result))
                        entry = {"source": source_name, "cabin_class": cabin_class, "error": error}
                        for key in ("error_type", "errno", "path", "retry_count"):
                            if result.get(key) is not None:
                                entry[key] = result[key]
                        source_errors.append(entry)
                        safe_log(f"[{source_name}] {cabin_class} 失败：{error}")
                        continue

                    enrichment_flights = [f for f in result.get("flights") or [] if isinstance(f, dict)]
                    if not enrichment_flights:
                        cabin_statuses[cabin_class] = "empty"
                        safe_log(f"[{source_name}] {cabin_class} 空结果，返回 0 个行李退改候选")
                        continue

                    # Publish only complete cabins, never a half-indexed failed result.
                    cabin_data = {}
                    for flight in enrichment_flights:
                        flight["cabin_class"] = flight.get("cabin_class") or cabin_class
                        combo = _flight_key(flight)
                        if combo and flight.get("extra"):
                            cabin_data[combo] = (flight["extra"], source_name)
                    enrichment_data.update(cabin_data)
                    enrichment_count += len(enrichment_flights)
                    cabin_counts[cabin_class] = len(enrichment_flights)
                    cabin_statuses[cabin_class] = "success"
                    safe_log(f"[{source_name}] {cabin_class} 成功，返回 {len(enrichment_flights)} 个行李退改候选")

                except (MissingRequestOutcome, InvalidRequestOutcomeStatus):
                    raise
                except Exception as exc:
                    cabin_statuses[cabin_class] = "failed"
                    error = _redact_api_key(str(exc))
                    source_errors.append(
                        {"source": source_name, "cabin_class": cabin_class, "error": error}
                    )
                    safe_log(f"[{source_name}] {cabin_class} 失败：{error}")

            source_stats[source_name] = {
                "count": enrichment_count,
                "cabin_counts": cabin_counts,
                "cabin_statuses": cabin_statuses,
                "invalid_offer_count": invalid_offer_count,
                "status": _enrichment_status(cabin_statuses),
                "role": "enrichment",
                "weight": 0.0,
                "route_type": resolved_route_type,
            }

        enriched_count = 0
        for flight in unique_flights:
            combo = _flight_key(flight)
            if combo in enrichment_data and not native_baggage_by_combo.get(combo):
                value, enrichment_source = enrichment_data[combo]
                extra = copy.deepcopy(flight.get("extra") or {})
                extra.update(_unbound_baggage_copy(value))
                flight["extra"] = extra
                flight["has_baggage_info"] = True
                _mark_unbound_baggage(flight, enrichment_source)
                enriched_count += 1
            elif not flight.get("has_baggage_info"):
                flight["has_baggage_info"] = False

        source_stats["total_raw"] = total_raw
        source_stats["after_dedup"] = len(unique_flights)
        source_stats["after_dedup_by_cabin"] = {
            cabin_class: sum(
                1
                for flight in unique_flights
                if (flight.get("cabin_class") or "economy") == cabin_class
            )
            for cabin_class in cabin_classes
        }
        source_stats["enriched_count"] = enriched_count

        resolved_collection_states = {
            str(item.get("state") or "")
            for item in collection_freshness
            if isinstance(item, dict)
        }
        if (
            resolved_collection_states
            and resolved_collection_states == {"panel_reused"}
        ):
            request_cache_status = "panel"
        elif not request_cache_statuses or "unknown" in request_cache_statuses:
            request_cache_status = "unknown"
        elif all(status == "panel" for status in request_cache_statuses):
            request_cache_status = "panel"
        elif all(status == "cache" for status in request_cache_statuses):
            request_cache_status = "cache"
        else:
            request_cache_status = "fresh"
        self.last_request_cache_status = request_cache_status

        safe_log(
            "source_stats: "
            + json.dumps(source_stats, ensure_ascii=False, indent=2)
        )

        sources_used = [
            key
            for key, value in source_stats.items()
            if isinstance(value, dict) and "成功" in value.get("status", "")
        ]

        collected_at = min(
            (str(value) for value in (
                *(row.get("collected_at") for row in collection_freshness),
                *(flight.get("collected_at") for flight in unique_flights),
            ) if value),
            default=run_collected_at if unique_flights else None,
        )
        result = {
            "flights": unique_flights,
            "price_insights": price_insights or {},
            "source": "+".join(sources_used),
            "source_stats": source_stats,
            "sources_used": "+".join(sources_used),
            "source_errors": source_errors,
            "fetch_evidence_units": fetch_evidence_units,
            "attempted_airport_pairs": [[origin, dest]],
            "dual_source_price_anomalies": dual_source_price_anomalies,
            "price_anomalies": self._find_price_anomalies(successful_results) + dual_source_price_anomalies,
            "raw_by_source": raw_by_source,
            "collected_at": collected_at,
            "request_cache_status": request_cache_status,
            "collection_freshness": collection_freshness,
        }
        self.last_source_stats = copy.deepcopy(source_stats)
        self.last_collection_freshness = copy.deepcopy(collection_freshness)
        self.last_raw_by_source = copy.deepcopy(raw_by_source)
        self.last_price_insights = copy.deepcopy(price_insights or {})
        self.last_collected_at = collected_at
        scoped_units = [{**copy.deepcopy(unit), "call_scope": copy.deepcopy(self.last_call_scope)}
                        for unit in fetch_evidence_units]
        self.last_fetch_evidence_units = scoped_units
        self.last_source_errors = copy.deepcopy(source_errors)
        self.last_call_snapshot = copy.deepcopy({**result, "fetch_evidence_units": scoped_units,
                                                 "call_scope": self.last_call_scope})
        return result if unique_flights else None

    def _ordered_search_sources(
        self,
        origin: str,
        dest: str,
        route_type: str | None = None,
        *,
        allow_source_injection: bool = True,
    ) -> list[FlightSource]:
        sources = list(self.search_sources)
        resolved_route_type = route_type_for(origin, dest, route_type or self.route_type)
        if allow_source_injection and resolved_route_type == "domestic" and not any(
            _source_name(source) == "juhe" for source in sources
        ):
            source = _instantiate_source("juhe")
            if source is not None:
                sources.append(source)
        return _apply_route_source_roles(sources, resolved_route_type)

    def _merge_flights(self, results: list[dict], is_domestic: bool = False) -> list[dict]:
        merged_by_combo = {}
        source_order_by_combo = {}

        for result in results:
            source = result.get("source")
            for flight in result.get("flights", []):
                combo = normalize_combo(flight.get("flight_combo", ""))
                if not combo:
                    continue

                data_source = flight.get("data_source") or source
                normalized_flight = {**copy.deepcopy(flight), "flight_combo": combo}
                price_sources = _source_names(data_source)
                candidate_price_source = (
                    str(flight.get("price_source") or "").lower()
                    or (price_sources[0] if price_sources else "unknown")
                )
                raw_combo = flight.get("flight_combo")
                if raw_combo and str(raw_combo) != combo:
                    normalized_flight.setdefault("raw_flight_combo", str(raw_combo))
                if combo not in merged_by_combo:
                    merged_by_combo[combo] = {
                        **normalized_flight,
                        "data_source": "+".join(_source_names(data_source)),
                        "price_source": candidate_price_source,
                    }
                    source_order_by_combo[combo] = []
                else:
                    if _should_replace_flight(merged_by_combo[combo], flight, is_domestic):
                        previous = merged_by_combo[combo]
                        merged_by_combo[combo] = {
                            **normalized_flight,
                            "data_source": "+".join(_source_names(data_source)),
                            "price_source": candidate_price_source,
                        }
                        _merge_flight_fields(merged_by_combo[combo], previous)
                    else:
                        _merge_flight_fields(merged_by_combo[combo], flight)

                _append_source_price(merged_by_combo[combo], data_source, flight.get("price"))

                for source_name in _source_names(data_source):
                    if source_name not in source_order_by_combo[combo]:
                        source_order_by_combo[combo].append(source_name)

        for combo, sources in source_order_by_combo.items():
            if sources:
                merged_by_combo[combo]["data_source"] = "+".join(sources)
                merged_by_combo[combo]["primary_source"] = merged_by_combo[combo].get(
                    "primary_source"
                ) or _primary_source_for_sources(sources, is_domestic)

        return list(merged_by_combo.values())

    def _find_price_anomalies(self, results: list[dict]) -> list[dict]:
        prices_by_combo = {}
        for result in results:
            source = result.get("source")
            for flight in result.get("flights", []):
                combo = normalize_combo(flight.get("flight_combo", ""))
                price = flight.get("price")
                if not combo or price is None:
                    continue
                prices_by_combo.setdefault(combo, []).append(
                    {
                        "source": source,
                        "flight_combo": flight.get("flight_combo"),
                        "price": float(price),
                    }
                )

        anomalies = []
        for entries in prices_by_combo.values():
            if len(entries) < 2:
                continue

            prices = [entry["price"] for entry in entries]
            min_price = min(prices)
            max_price = max(prices)
            if min_price <= 0:
                continue

            diff_pct = ((max_price - min_price) / min_price) * 100
            if diff_pct > PRICE_GAP_DISCLOSE_PCT:
                anomalies.append(
                    {
                        "flight_combo": entries[0]["flight_combo"],
                        "min_price": min_price,
                        "max_price": max_price,
                        "diff_pct": round(diff_pct, 1),
                        "sources": entries,
                    }
                )

        return anomalies
