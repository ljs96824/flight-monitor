import inspect
import copy
import hashlib
import json
import logging
import math
import os
import re
import traceback
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

try:
    import httpx
except ModuleNotFoundError:  # Optional: only needed for PythonAnywhere payload sync.
    httpx = None
from dotenv import load_dotenv
from airports import AIRPORTS, location_error_message, resolve_location
from airlines import canonicalize_airline_lcc_policy, resolve_lcc_policy


BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

from atomic_json_store import check_json_nesting, parse_json_text, read_json, update_json, write_text_atomic
# 加载环境变量
load_dotenv(BASE_DIR / ".env", encoding="utf-8")

from project_time import SHANGHAI_TZ
from analyzer import (
    is_refund_change_required,
    refund_change_preferences,
    apply_default_rules,
    analyze_all_flights,
    build_current_low_price_offer,
    apply_low_price_evaluation,
    analyze_price_calendar,
    analyze_round_trip,
    build_price_hint_from_calendar,
    calc_buy_vs_wait_risk,
    determine_cabins,
    flight_itinerary_identity_key,
    get_total_passengers,
    migrate_old_subscription,
    price_position_description,
    waiting_risk_description,
)
from collector import _normalize_detail_flight, save_raw_response
from api_usage import load_usage_strict, usage_ledger_health, usage_snapshot
from basket_sentinel import basket_run_expectation, read_basket_round_evidence, run_basket_sentinel
from collection_plan import _airport_matrix_pairs, build_collection_plan, load_collection_settings, unplannable_trip_date
from collection_singleflight import (
    acquire_collection_singleflight,
    collection_busy_status,
)
from constraint_fingerprint import constraint_fingerprint
import delivery_receipts
from detail_access import canonical_detail_uuid, delivery_payload_with_detail_token as _raw_delivery_payload_with_detail_token
from detail_publish import (
    UPLOAD_DECLINED,
    UPLOAD_ERROR,
    UPLOAD_NOT_ATTEMPTED,
    UPLOAD_SUCCEEDED,
    build_detail_publish_receipt,
    pa_payload_directory,
    pa_same_directory,
    page_only_delivered as _raw_page_only_delivered,
)
from email_notifier import render_email, send_email
from filename_utils import sanitize_filename
from health_check import system_health_check
from local_file_lock import file_lock
from log_utils import end_round_log_archive, redact_text, safe_log, safe_log_json, start_round_log_archive
from round_cleanup import RoundCleanup
from notification_config import normalize_notification_goals
from observation_time import canonicalize_observed_at
from observations_store import get_current_round, reset_current_round, set_current_round
from notifier import (
    build_notification_payload,
    build_local_low_price_payload,
    persist_notification_payload,
    render_detail_html,
    render_pushplus_sections,
    send,
)
from price_calendar import load_calendar, update_calendar
from request_cache import (
    activate_collection_plan,
    deactivate_collection_plan,
    print_request_cache_stats,
    start_request_cache_round,
)
import plan_tracker
from plan_tracker import feedback_acknowledgement
from provenance import build_route_provenance_context_from_info
from retention import log_retention_dry_run
from source_profiles import get_source_profile, source_supports_cabin
from sources.aggregator import (
    FlightAggregator,
    _redact_api_key,
    build_default_sources,
    is_domestic_route,
    route_type_for,
)
import storage
from storage import (
    evaluate_and_persist_low_price_alert,
    resolve_low_price_method_version,
    get_constraint_epoch_boundary,
    get_constraint_history_limit,
    get_roundtrip_price_history,
    get_lowest_price_history,
    get_previous_snapshot_prices,
    init_db,
    save_roundtrip_snapshot,
    save_flight_details,
)
from sync_subscriptions import (
    EXIT_SUBSCRIPTIONS_MISSING,
    SubscriptionInputMissing,
    require_subscriptions_file,
    subscription_input_missing_line,
    sync_subscriptions,
)
from ops_alert import alert_subscription_input_missing
from subscription_attempts import record_subscription_attempt
from subscription_identity import persisted_subscription_id
from subscription_preflight import (
    evaluate_subscription_preflight,
    shanghai_today as _shanghai_today,
)
from tracker import log_signal
from tcurve import build_notification_tcurve
from forecast import build_notification_forecast

from workload_class import (
    MANUAL_LIVE,
    SCHEDULED_USER_MONITOR,
    UNKNOWN,
)
from config_loader import DEFAULT_CONFIG_PATH, RUNTIME_CONFIG_PATH


# 日志配置
LOG_PATH = DATA_DIR / "monitor.log"
logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)

ANALYSIS_LOG = DATA_DIR / "analysis_log.jsonl"
SUBSCRIPTIONS_PATH = DATA_DIR / "subscriptions.json"
DELIVERY_RECEIPTS_PATH = DATA_DIR / "delivery_receipts.json"
PAGE_PAYLOADS_DIR = DATA_DIR / "payloads"
CONFIG_PATH = DEFAULT_CONFIG_PATH
RUNTIME_SETTINGS_PATH = RUNTIME_CONFIG_PATH
API_USAGE_PATH = DATA_DIR / "api_usage.json"
BASKET_SENTINEL_STATE_PATH = DATA_DIR / "basket_sentinel.json"
BASKET_STATE_PATH = DATA_DIR / "basket_state.json"
ROUND_LOG_ROOT = DATA_DIR / "logs" / "rounds"
PYTHONANYWHERE_PAYLOAD_PATH = "/home/{user}/flight-monitor/data/payloads/{filename}"
AIRPORT_COMBINATION_MIN_OPTIONS = 5
EXIT_OK = 0
EXIT_BATCH_FAILED = 1
EXIT_SINGLEFLIGHT_BUSY = 6

_SOURCE_ENV_KEYS = {
    "hasdata": "HASDATA_KEY",
    "duffel": "DUFFEL_TOKEN",
    "juhe": "JUHE_FLIGHT_KEY",
}


def _subscription_label(sub: dict) -> str:
    name = str(sub.get("name") or "").strip()
    if name and name != "网页订阅":
        return name
    for key in ("_index", "index", "id", "subscription_id"):
        value = sub.get(key)
        if value not in (None, ""):
            return str(value)
    return f"{sub.get('origin') or '?'}->{sub.get('destination') or '?'}"


def _subscription_route_label(sub: dict) -> str:
    return f"{sub.get('origin') or '?'}->{sub.get('destination') or '?'}"


def _distinct_cabin_classes(value) -> list[str]:
    """R22："省API"估算的舱位计数口径——单个字符串算一个舱位，空值与列表里的空项按经济舱(与采集计划、请求缓存键一致)，
    同一舱位只算一次；本函数对任何写法都不抛错。"""
    if isinstance(value, (list, tuple)):
        return list(dict.fromkeys(str(item or "economy") for item in value)) or ["economy"]
    return [str(value)] if value else ["economy"]


def _estimated_saved_api_calls(sub: dict) -> int:
    """估算目标日首轮本会发出的真实外部请求数，Juhe 过去日期守卫不计。"""
    profile = get_source_profile(sub.get("route_type"))
    enabled_external_sources = 0
    for spec in profile.get("sources") or []:
        source_name = str(spec.get("name") or "").lower()
        if source_name == "juhe":
            continue
        env_key = _SOURCE_ENV_KEYS.get(source_name)
        if env_key is None or os.environ.get(env_key):
            enabled_external_sources += 1
    # R22：机场与舱位按本轮实际采集的取值计数，不再对字符串按字符计数。机场用 _subscription_airports——与
    # collect_for_airport_matrix 的入参同一函数(单个字符串算一个机场、兼容 basic 字段、启用机场限于全部机场)；重复机场只算一次。
    origins = _subscription_airports(sub, "origin_airports_active", "origin_airports", "origin")
    destinations = _subscription_airports(sub, "destination_airports_active", "destination_airports", "destination")
    airport_combinations = max(1, len(dict.fromkeys(origins))) * max(1, len(dict.fromkeys(destinations)))
    cabin_count = len(_distinct_cabin_classes(sub.get("cabin_classes")))
    return enabled_external_sources * airport_combinations * cabin_count


def _log_preflight_skip(sub: dict, preflight: dict) -> None:
    reason_code = str(preflight.get("reason_code") or "")
    if reason_code != "expired":
        safe_log(
            f"[订阅前置校验] 订阅={_subscription_label(sub)} "
            f"航线={_subscription_route_label(sub)} 结果=跳过 "
            f"原因={preflight.get('reason') or sub.get('invalid_reason') or reason_code or '订阅无效'} "
            f"省API={_estimated_saved_api_calls(sub)}"
        )
        return
    latest = preflight.get("latest_date")
    safe_log(
        f"[订阅前置校验] 订阅={_subscription_label(sub)} "
        f"航线={_subscription_route_label(sub)} 结果=跳过 "
        f"原因=全部采集日期已过期(最晚={latest.isoformat() if latest else '不可解析'}) "
        f"省API={_estimated_saved_api_calls(sub)}"
    )


def _source_error_items(aggregator=None, data=None) -> list[dict]:
    errors = []
    if isinstance(data, dict):
        errors.extend(data.get("source_errors") or [])
    if not errors and aggregator is not None:
        errors.extend(getattr(aggregator, "last_source_errors", None) or [])
    unique = []
    seen = set()
    for item in errors:
        if not isinstance(item, dict):
            continue
        key = _source_error_key(item)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _format_source_failure_reason(source_errors=None, reason: str | None = None) -> str:
    parts = []
    for item in source_errors or []:
        source = str(item.get("source") or "source")
        detail = _redact_api_key(str(item.get("error") or "返回失败"))
        parts.append(f"{source}:{detail}")
    if not parts:
        parts.append(_redact_api_key(str(reason or "采集未返回有效航班")))
    return "; ".join(parts)


def _build_collection_leg_failure(
    direction_code: str,
    date_str: str,
    origin_airports,
    destination_airports,
    source_errors,
) -> dict:
    direction = "返程" if direction_code == "return" else "去程"
    errors = [dict(item) for item in (source_errors or []) if isinstance(item, dict)]
    return {
        "direction": direction,
        "direction_code": direction_code,
        "date": str(date_str or ""),
        "origin_airports": list(origin_airports or []),
        "destination_airports": list(destination_airports or []),
        "source_errors": errors,
        "reason": _format_source_failure_reason(errors),
    }


def _should_skip_low_price_alert(sub: dict, analysis: dict) -> bool:
    """数据完整时才允许低价策略静默跳过；采集失败必须通知用户。"""
    return bool(
        (sub.get("hard_constraints", {}) or {}).get("budget_strategy")
        == "low_price_alert"
        and not analysis.get("low_price_alert_triggered", False)
        and not analysis.get("collection_failures")
    )


# R34：低价"无法判断"一次性能力提示。去重键 = (持久化订阅身份, 规范化判断配置哈希)，
# 不含本轮报价、样本数、采集时间、round_id、发送结果或任何密钥。
LOW_PRICE_NOTICE_STATE_PATH = DATA_DIR / "low_price_notice_state.json"

LOW_PRICE_NOTICE_TEXT_ROUNDTRIP = (
    "当前尚不能判断整个往返行程是否进入低价区。"
    "去程单程历史不能代表往返总价；本消息仅说明提醒能力暂不可用，不是低价提醒。"
)
LOW_PRICE_NOTICE_TEXT_DEFAULT = (
    "当前缺少可用于该订阅的去重后的合格报价观测，"
    "暂时不能判断是否进入低价区。此消息不是低价提醒。"
)


def _low_price_notice_config_hash(
    sub: dict,
    *,
    active_origins,
    active_dests,
    constraint_fp,
    round_trip: bool,
    return_date,
    passengers,
    search_sources,
) -> str:
    """能力提示去重配置哈希：只含规范化判断配置，不含运行证据与通知回执。"""
    hard = sub.get("hard_constraints", {}) or {}
    strategy = hard.get("budget_strategy") or sub.get("budget_strategy") or "explicit"
    origins = sorted({str(code or "").upper() for code in (active_origins or []) if code})
    dests = sorted({str(code or "").upper() for code in (active_dests or []) if code})
    sources = sorted({type(source).__name__ for source in (search_sources or [])})
    payload = {
        "schema": "low-price-notice-v1",
        "method_version": resolve_low_price_method_version(is_refund_change_required(sub)),
        "cabin_target": [hard.get("cabin_arrangement") or sub.get("cabin_arrangement"),
                        hard.get("cabin_policy"), hard.get("cabin_allocation") or sub.get("cabin_allocation")],
        "rule": {"threshold_percentile": 0.30, "min_samples": 5},
        "budget_strategy": str(strategy),
        "route": [str(sub.get("origin") or ""), str(sub.get("destination") or "")],
        "dates": [str(sub.get("depart_date") or ""), str(return_date or "")],
        "trip": {
            "round_trip": bool(round_trip),
            "same_day_round_trip": bool(
                sub.get("same_day_round_trip") or hard.get("same_day_round_trip")
            ),
        },
        "date_flexibility": [
            str(sub.get("date_flexibility", 0)),
            str(sub.get("return_date_flexibility", 0)),
        ],
        "airports": {"origins": origins, "destinations": dests},
        "passengers": passengers or {},
        "amount_scope": [
            str(hard.get("max_budget_scope") or hard.get("budget_scope") or ""),
            str(hard.get("target_price_scope") or ""),
            "roundtrip" if round_trip else "oneway",
            str(sub.get("currency") or ""),
        ],
        "constraint_fingerprint": str(constraint_fp or ""),
        "mode": str(sub.get("mode", "balanced")),
        "priorities": sub.get("priorities"),
        "sources": sources,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _low_price_notice_recorded(notice_key: str) -> bool:
    if not LOW_PRICE_NOTICE_STATE_PATH.exists():
        return False
    state = read_json(LOW_PRICE_NOTICE_STATE_PATH)
    return bool(isinstance(state, dict) and notice_key in state)


def _record_low_price_notice(notice_key: str, reason: str) -> None:
    def add(current):
        state = dict(current) if isinstance(current, dict) else {}
        state[notice_key] = {
            "notified_at": datetime.now().isoformat(timespec="seconds"),
            "reason": reason,
        }
        return state

    update_json(LOW_PRICE_NOTICE_STATE_PATH, add, missing={})


def _handle_low_price_unknown(sub: dict, analysis: dict, **hash_inputs) -> None:
    """低价 unknown：同一订阅同一配置只提示一次能力受限，不发完整行情。"""
    reason = str(analysis.get("low_price_alert_reason") or "")
    route_label = _subscription_route_label(sub)
    stable_id = persisted_subscription_id(sub)
    if not stable_id:
        # 身份缺失属输入异常：不发共同空键记录，也不声称已可靠提示。
        safe_log(
            f"[低价提示] 订阅缺少持久化身份，本轮不发能力提示 "
            f"订阅={_subscription_label(sub)} 航线={route_label}"
        )
        return
    config_hash = _low_price_notice_config_hash(sub, **hash_inputs)
    notice_key = f"{stable_id}:{config_hash}"
    if _low_price_notice_recorded(notice_key):
        print("[推送] 低价判断缺少同口径历史，本轮配置已提示过，跳过推送")
        return
    text = (
        LOW_PRICE_NOTICE_TEXT_ROUNDTRIP
        if reason == "roundtrip_history_not_supported"
        else LOW_PRICE_NOTICE_TEXT_DEFAULT
    )
    if reason == "no_valid_offers" and analysis.get("low_price_alert_subreason") == "refund_change_pending_confirmation":
        text = ("当前采集到的报价退改签资格待确认，参考价不触发低价提醒、亦不计入合格低价历史，"
                "待出现已确认可退可改报价并积累同口径样本后再评估。")
    goals = normalize_notification_goals(sub.get("notification_goals"))
    method = goals["method"]
    email = goals["email"]
    channels, errors = _send_alert_channels(
        method, email, f"【低价提醒能力提示】{route_label}", text
    )
    for channel, exc in errors.items():
        safe_log(f"[低价提示] 发送失败 渠道={channel}: {type(exc).__name__}: {exc}")
    _log_alert_channels("[低价提示渠道] ", sub, method, channels, errors, route=route_label)
    if channels["email_sent"] or channels["pushplus_sent"]:
        _record_low_price_notice(notice_key, reason)
        safe_log(f"[低价提示] 已发送并记录 订阅={_subscription_label(sub)} 原因={reason}")
    else:
        safe_log(
            f"[低价提示] 未被任何渠道受理，不记录，下轮重试 "
            f"订阅={_subscription_label(sub)} 原因={reason}"
        )


def _log_subscription_failure(sub: dict, *, source_errors=None, reason: str | None = None) -> None:
    message = _format_source_failure_reason(source_errors, reason)
    safe_log(
        f"[订阅处理失败] 订阅={_subscription_label(sub)} "
        f"航线={_subscription_route_label(sub)} 原因={message}"
    )


def _send_alert_channels(method, email, title: str, content: str) -> tuple[dict, dict]:
    """逐渠道发送告警类消息，一个渠道抛错不影响另一个渠道。

    取值：None=未尝试该渠道；False=已尝试但未被受理(含未填邮箱、发送抛错)；True=已被受理。
    """
    channels = {"email_sent": None, "pushplus_sent": None}
    errors = {}
    if method in {"email", "both"}:
        channels["email_sent"] = False
        if email:
            try:
                channels["email_sent"] = bool(send_email(email, title, content, {}))
            except Exception as exc:
                errors["email"] = exc
    if method in {"pushplus", "both"}:
        channels["pushplus_sent"] = False
        try:
            channels["pushplus_sent"] = bool(send(content, title=title))
        except Exception as exc:
            errors["pushplus"] = exc
    return channels, errors


def _log_alert_channels(prefix: str, sub: dict, method, channels: dict, errors: dict, route=None) -> None:
    """告警类消息的分渠道结构化记录；记录失败不影响发送结论。"""
    try:
        record = {"subscription": _subscription_label(sub)}
        if route:
            record["route"] = route
        record.update(
            method=method,
            email_sent=channels["email_sent"],
            pushplus_sent=channels["pushplus_sent"],
            any_sent=bool(channels["email_sent"] or channels["pushplus_sent"]),
        )
        for channel, exc in errors.items():
            record[f"{channel}_error"] = type(exc).__name__
        safe_log_json(prefix, record)
    except Exception as exc:
        print(f"{prefix.strip()} 记录失败: {type(exc).__name__}")


def _notify_subscription_failure(sub: dict, *, source_errors=None, reason: str | None = None) -> bool:
    notification_goals = normalize_notification_goals(sub.get("notification_goals"))
    method = notification_goals["method"]
    email = notification_goals["email"]
    failure_reason = redact_text(_format_source_failure_reason(source_errors, reason))
    route_label = _subscription_route_label(sub)
    content = (
        f"本次采集失败: {route_label}<br>"
        f"原因: {failure_reason}<br>"
        "订阅已保留,下轮自动重试。"
    )
    channels, errors = _send_alert_channels(method, email, f"【航班监控采集失败】{route_label}", content)
    for channel, exc in errors.items():
        safe_log(f"[失败通知] 发送失败 渠道={channel}: {type(exc).__name__}: {exc}")
    sent = bool(channels["email_sent"] or channels["pushplus_sent"])
    _log_alert_channels("[失败通知渠道] ", sub, method, channels, errors, route=route_label)
    if not sent:
        sub["last_failure"] = {
            "route": route_label,
            "reason": failure_reason,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        safe_log(f"[失败通知] 未发送,已记录状态 订阅={_subscription_label(sub)} 原因={failure_reason}")
    return sent

def _notify_system_alert(subscriptions: list[dict], title: str, content: str) -> bool:
    """Send one operational alert through the first configured subscription channel."""
    for sub in subscriptions or []:
        goals = normalize_notification_goals(sub.get("notification_goals"))
        method = goals["method"]
        email = goals["email"]
        if method == "page_only":
            continue
        channels, errors = _send_alert_channels(method, email, title, content)
        for channel, exc in errors.items():
            safe_log(f"[篮子哨兵] 通知渠道失败 渠道={channel} 原因={type(exc).__name__}:{exc}")
        _log_alert_channels("[告警渠道] ", sub, method, channels, errors)
        if channels["email_sent"] or channels["pushplus_sent"]:
            return True
    safe_log("[篮子哨兵] 无可用通知渠道")
    return False


def _basket_run_expectation_for_main() -> dict:
    from research_state_store import load_research_state

    try:
        settings = load_collection_settings(
            CONFIG_PATH,
            runtime_path=RUNTIME_SETTINGS_PATH,
            require_runtime=True,
        )
    except Exception as exc:
        safe_log(f"[篮子哨兵] 篮子配置不可读,按应运行检查 原因={type(exc).__name__}:{exc}")
        settings = None
    state = None
    try:
        if BASKET_STATE_PATH.exists():
            state = load_research_state(BASKET_STATE_PATH)
    except Exception as exc:
        safe_log(f"[篮子哨兵] 篮子状态不可读,按应运行检查 原因={type(exc).__name__}:{exc}")
    return basket_run_expectation(settings, state)


def _run_basket_sentinel_for_main(
    subscriptions: list[dict],
    *,
    now: datetime | None = None,
) -> dict:
    threshold = os.getenv("BASKET_SENTINEL_AFTER", "20:00")
    try:
        expectation = _basket_run_expectation_for_main()
        if not expectation["expected"]:
            safe_log(f"[篮子哨兵] 今日不要求篮子运行 原因={expectation['reason']}")
            return {"due": False, "notified": False, "status": "not_expected", "reason": expectation["reason"]}
        return run_basket_sentinel(
            usage_payload=load_usage_strict(API_USAGE_PATH),
            now=now,
            threshold=threshold,
            state_path=BASKET_SENTINEL_STATE_PATH,
            round_evidence=read_basket_round_evidence(ROUND_LOG_ROOT, (now or datetime.now()).date()),
            expectation_reason=expectation["reason"],
            notifier=lambda title, content: _notify_system_alert(
                subscriptions,
                title,
                content,
            ),
        )
    except Exception as exc:
        safe_log(f"[篮子哨兵] 检查失败 原因={type(exc).__name__}:{exc}")
        return {"due": False, "notified": False, "status": "error"}





def _make_round_id(sub: dict) -> str:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    raw_suffix = sub.get("_index") or sub.get("index") or sub.get("id") or "sub"
    suffix = re.sub(r"[^0-9A-Za-z_-]+", "_", str(raw_suffix)).strip("_")[:80]
    return f"{stamp}_{suffix or 'sub'}"


def _make_collection_round_id() -> str:
    return datetime.now().strftime("collection_%Y%m%dT%H%M%S%f")


def _collection_plan_log_options() -> dict:
    settings = load_collection_settings(
        CONFIG_PATH,
        runtime_path=RUNTIME_SETTINGS_PATH,
        require_runtime=True,
    )
    ledger_health = usage_ledger_health(API_USAGE_PATH)
    usage_payload = ledger_health.get("usage")
    if usage_payload is None:
        load_usage_strict(API_USAGE_PATH)
    if not ledger_health["healthy"]:
        safe_log(
            "[配额台账] 用户监控保守模式 "
            f"pending={ledger_health['pending_reconciliation_count']} "
            f"审计错误={ledger_health.get('audit_error') or '无'};研究采样保持停用"
        )
    return {
        "quota_budgets": settings["source_quota_budget"],
        "quota_low_remaining_threshold": settings[
            "source_quota_low_remaining_threshold"
        ],
        "usage_snapshot": usage_snapshot(usage_payload),
        "freshness_hours": settings["freshness_hours"],
        "fresh_scope": settings["sub_round_fresh_scope"],
    }

def _first_airport(codes, fallback):
    values = [str(code).strip().upper() for code in (codes or []) if str(code or "").strip()]
    return values[0] if values else str(fallback or "").strip().upper()

def _normalize_price_scope(value) -> str:
    text = str(value or "per_person").strip().lower()
    if text in {"all", "total", "all_passengers", "all_passenger", "overall", "整单", "全员", "全部人"}:
        return "all"
    return "per_person"


def _subscription_passengers(sub: dict):
    if not isinstance(sub, dict):
        return None
    soft = sub.get("soft_preferences") or {}
    preferences = sub.get("preferences") or {}
    passengers = sub.get("passengers") or soft.get("passengers") or preferences.get("passengers")
    if isinstance(passengers, dict) and any(passengers.values()):
        return passengers
    _count, normalized = get_total_passengers(sub)
    return normalized if isinstance(normalized, dict) else None


def _clean_airport_codes(codes) -> list[str]:
    if isinstance(codes, str):
        codes = [codes]
    return [str(code).strip().upper() for code in (codes or []) if str(code or "").strip()]


_TOP_LEVEL_LIST_FIELDS = (
    "cabin_classes", "origin_airports", "origin_airports_active",
    "destination_airports", "destination_airports_active", "dest_airports",
)
_BASIC_LIST_FIELDS = (
    "origin_airports", "origin_airports_active", "destination_airports",
    "destination_airports_active", "dest_airports", "dest_airports_active",
)


def _check_list_field_shapes(item: dict) -> None:
    """R18：舱位与机场列表字段只接受字符串或由字符串组成的列表；空值照旧按缺省处理。

    类型不对时抛 ValueError，只报字段名与类型名、不带原值；加载器把它计为规范化失败，整批照常。
    basic 非空却不是对象(例如键值对数组)时同样报类型无效：迁移旧格式时它会被转成对象，其中的字段就绕过了检查。
    """
    basic = item.get("basic")
    if basic and not isinstance(basic, dict):
        raise ValueError(f"basic 类型无效({type(basic).__name__})")
    for container, prefix, keys in ((item, "", _TOP_LEVEL_LIST_FIELDS), (basic or {}, "basic.", _BASIC_LIST_FIELDS)):
        for key in keys:
            value = container.get(key)
            if not value or isinstance(value, str):
                continue
            if isinstance(value, (list, tuple)):
                strange = [entry for entry in value if not isinstance(entry, str)]
                if not strange:
                    continue
                raise ValueError(f"{prefix}{key} 类型无效({type(value).__name__}含{type(strange[0]).__name__})")
            raise ValueError(f"{prefix}{key} 类型无效({type(value).__name__})")


def _check_planned_trip_dates(subscription: dict) -> None:
    """R19：采集计划要用的去程与返程日期须能按低价日历口径展开(前 10 个字符按 ISO 日期解析，并能取到前后 14 天)。

    展开不了时抛 ValueError，只报字段名、不带原值；加载器把它计为规范化失败，坏订阅不进入采集计划、不产生请求，
    其他订阅照常。顶层去程为空的记录照旧由加载器剔除，不在此检查；日期弹性等其他字段不在此检查。
    """
    if not subscription.get("depart_date"):
        return
    field = unplannable_trip_date(subscription)
    if field:
        raise ValueError(f"{field} 日期无效")


def _resolved_airport_codes(location_info: dict) -> list[str]:
    """只接受 resolve_location 从 AIRPORTS 主字典推导出的 IATA。"""
    return [
        code
        for code in _clean_airport_codes((location_info or {}).get("airports"))
        if code in AIRPORTS
    ]


def _subscription_airports(sub: dict, active_key: str, all_key: str, fallback_key: str) -> list[str]:
    basic = sub.get("basic") or {}
    active = _clean_airport_codes(sub.get(active_key) or basic.get(active_key))
    all_codes = _clean_airport_codes(sub.get(all_key) or basic.get(all_key))
    if not all_codes and all_key == "destination_airports":
        all_codes = _clean_airport_codes(basic.get("dest_airports"))
    fallback = _clean_airport_codes([sub.get(fallback_key)])
    if active:
        if all_codes:
            filtered = [code for code in active if code in all_codes]
            return filtered or active
        return active
    return all_codes or fallback


def _subscription_route_type(sub: dict, origins: list[str], destinations: list[str]) -> str:
    basic = sub.get("basic") or {}
    constraints = sub.get("constraints") or {}
    explicit = (
        basic.get("route_type")
        or sub.get("route_type")
        or constraints.get("route_type")
    )
    origin = _first_airport(origins, sub.get("origin"))
    dest = _first_airport(destinations, sub.get("destination"))
    return route_type_for(origin, dest, explicit)


def _flight_airport_value(flight: dict, kind: str) -> str:
    if not isinstance(flight, dict):
        return ""
    if kind == "departure":
        keys = ("departure_airport", "dep_airport", "origin", "from")
        search_key = "search_origin"
        segment_keys = ("dep_airport", "departure_airport", "origin")
        segment_index = 0
    else:
        keys = ("arrival_airport", "arr_airport", "destination", "to")
        search_key = "search_destination"
        segment_keys = ("arr_airport", "arrival_airport", "destination")
        segment_index = -1
    for key in keys:
        value = str(flight.get(key) or "").strip().upper()
        if value:
            return value
    segments = flight.get("segments") or flight.get("flights") or flight.get("legs") or []
    if isinstance(segments, list) and segments:
        segment = segments[segment_index] if isinstance(segments[segment_index], dict) else {}
        for key in segment_keys:
            value = str(segment.get(key) or "").strip().upper()
            if value:
                return value
    return str(flight.get(search_key) or "").strip().upper()


def _filter_data_to_airports(data: dict | None, origins: list[str], destinations: list[str]) -> dict | None:
    if not data:
        return data
    active_origins = set(_clean_airport_codes(origins))
    active_dests = set(_clean_airport_codes(destinations))
    filtered = []
    for flight in data.get("flights", []) or []:
        dep = _flight_airport_value(flight, "departure")
        arr = _flight_airport_value(flight, "arrival")
        if dep and active_origins and dep not in active_origins:
            continue
        if arr and active_dests and arr not in active_dests:
            continue
        filtered.append(flight)
    data = dict(data)
    data["flights"] = filtered
    data["total_count"] = len(filtered)
    if isinstance(data.get("source_stats"), dict):
        data["source_stats"]["after_active_airport_filter"] = len(filtered)
    return data


def _calendar_source_for_route(aggregator: FlightAggregator, origin: str, dest: str):
    sources = aggregator._ordered_search_sources(origin, dest)
    if is_domestic_route(origin, dest):
        for source in sources:
            if str(getattr(source, "name", "")).lower() == "juhe":
                return source
    return sources[0] if sources else None


def _price_hint_route_candidates(origin: str, dest: str) -> list[str]:
    origin_info = resolve_location(origin)
    dest_info = resolve_location(dest)
    if origin_info.get("type") == "unknown" or dest_info.get("type") == "unknown":
        return []
    routes = []
    for origin_code in origin_info.get("airports") or []:
        for dest_code in dest_info.get("airports") or []:
            if origin_code not in AIRPORTS or dest_code not in AIRPORTS:
                continue
            routes.extend(
                [
                    f"{origin_code}-{dest_code}",
                    f"{origin_code}_{dest_code}",
                    f"{origin_code}→{dest_code}",
                ]
            )
    return routes


def price_hint_for_route(origin: str, dest: str, *, data_dir: Path | None = None) -> dict:
    """Read local low-price calendar data and return a form-friendly anchor."""
    for route in _price_hint_route_candidates(origin, dest):
        calendar = load_calendar(route, data_dir=data_dir)
        hint = build_price_hint_from_calendar(calendar)
        if hint.get("has_data"):
            hint["route"] = route
            return hint
    return {
        "has_data": False,
        "low": None,
        "high": None,
        "typical": None,
        "sample_count": 0,
        "scope": "oneway",
    }


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y", "on"}
    return bool(value)


def _valid_price(value) -> bool:
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(price) and price > 0


def _map_transfer_policy(policy: str | None) -> str:
    mapping = {
        "direct_only": "must",
        "must": "must",
        "reasonable": "flexible",
        "short_ok": "flexible",
        "flexible": "flexible",
        "cheap_ok": "cheap_ok",
        "price_first": "cheap_ok",
    }
    return mapping.get(policy or "", "flexible")


def _map_red_eye_policy(policy: str | None) -> str:
    mapping = {
        "not_allowed": "reject",
        "reject": "reject",
        "allowed": "flexible",
        "accept": "flexible",
        "flexible": "flexible",
        "cheap_ok": "cheap_ok",
    }
    return mapping.get(policy or "", "reject")


def _departure_policy_from_legacy(policy: str | None) -> str:
    if policy in {"not_allowed", "reject", "cheap_ok"}:
        return "no_redeye"
    if policy in {"allowed", "accept", "flexible"}:
        return "any"
    return "after_06"


def _normalize_goals(notification_goals: dict | None, legacy_goals) -> list[str]:
    goal_aliases = {
        "price_drop_alert": "price_drop_alert",
        "price_target": "price_drop_alert",
        "low_price_alert": "price_drop_alert",
        "buy_timing": "buy_timing",
        "price_risk_alert": "buy_timing",
        "price_rise_alert": "buy_timing",
        "cheaper_date": "cheaper_date",
        "best_overall": "best_overall",
        "better_same_day": "best_overall",
    }

    raw_goals = []
    if isinstance(notification_goals, dict):
        primary = notification_goals.get("primary")
        secondary = notification_goals.get("secondary", [])
        if primary:
            raw_goals.append(primary)
        if isinstance(secondary, list):
            raw_goals.extend(secondary)
    if isinstance(legacy_goals, list):
        raw_goals.extend(legacy_goals)

    normalized = []
    for goal in raw_goals:
        mapped = goal_aliases.get(goal)
        if mapped and mapped not in normalized:
            normalized.append(mapped)
    return normalized


def _invalid_location_subscription(
    item: dict,
    *,
    origin_value,
    destination_value,
    origin_info: dict,
    destination_info: dict,
) -> dict:
    invalid_values = []
    if origin_info.get("type") == "unknown":
        invalid_values.append(("出发地", str(origin_value or "").strip()))
    if destination_info.get("type") == "unknown":
        invalid_values.append(("目的地", str(destination_value or "").strip()))
    if len(invalid_values) == 1:
        invalid_reason = f"地点无法解析(输入={invalid_values[0][1] or '空'})"
    else:
        details = "、".join(f"{label}输入={value or '空'}" for label, value in invalid_values)
        invalid_reason = f"地点无法解析({details})"

    basic = item.get("basic") if isinstance(item.get("basic"), dict) else {}
    invalid = dict(item)
    invalid.update(
        {
            "_index": item.get("_index", item.get("index")),
            "name": item.get("name") or "网页订阅",
            "origin": origin_value,
            "destination": destination_value,
            "depart_date": item.get("depart_date") or basic.get("depart_date") or "",
            "status": "invalid",
            "validation_status": "invalid",
            "invalid_reason": invalid_reason,
            "validation_errors": [
                location_error_message("origin", origin_info)
                for _label, _value in invalid_values
                if _label == "出发地"
            ]
            + [
                location_error_message("destination", destination_info)
                for _label, _value in invalid_values
                if _label == "目的地"
            ],
        }
    )
    return invalid


CUSTOM_TIME_PREFERENCE_KEYS = (
    "time_preference", "time_preference_mode", "departure_time_windows", "arrival_time_windows",
    "outbound_departure_time_windows", "outbound_arrival_time_windows",
    "return_departure_time_windows", "return_arrival_time_windows",
    "time_window_sources", "red_eye_policy_source",
)


def _custom_time_preferences(sub: dict, *, hard_first: bool = False) -> dict:
    order = (
        ("hard_constraints", "constraints", "soft_preferences", "preferences")
        if hard_first else ("soft_preferences", "preferences", "hard_constraints", "constraints")
    )
    containers = [sub.get(key) or {} for key in order] + [sub]
    result = {}
    for key in CUSTOM_TIME_PREFERENCE_KEYS:
        for container in containers:
            if isinstance(container, dict) and container.get(key) is not None:
                result[key] = copy.deepcopy(container[key])
                break
    return result


def _quiet_migrate_subscription(item):
    """Handle the logged legacy alias on the private copy without muting other threads."""
    soft = item.get("soft_preferences") or {}
    hard = item.get("hard_constraints") or {}
    airlines = (item.get("advanced_rules") or {}).get("airlines") or {}
    policy = (soft.get("airline_policy") or hard.get("airline_policy")
              or airlines.get("preference") or item.get("airline_policy"))
    airline, lcc, migrated = canonicalize_airline_lcc_policy(policy, resolve_lcc_policy(item, "any"))
    if not migrated:
        return migrate_old_subscription(item)

    item["soft_preferences"] = dict(soft, airline_policy=airline)
    result = migrate_old_subscription(item)
    for section in (result, result["hard_constraints"]):
        if section.get("airline_policy") == "no_lcc":
            section["airline_policy"] = airline
        section["lcc_policy"] = lcc
    result["constraints"]["lcc_policy"] = lcc
    advanced = result["advanced_rules"]
    advanced["airlines"] = dict(advanced.get("airlines") or {}, preference=airline, lcc_policy=lcc)
    return result


def _normalize_subscription(item: dict, *, quiet: bool = False) -> dict:
    from cabin_allocation import find_explicit_cabin_allocation, validate_cabin_allocation

    # R18：按原始写法检查列表字段形态，报出的字段位置与订阅文件里的写法一致。
    _check_list_field_shapes(item)
    item = copy.deepcopy(item)
    item = _quiet_migrate_subscription(item) if quiet else migrate_old_subscription(item)
    hard_constraints = dict(item.get("hard_constraints") or {})
    soft_preferences = dict(item.get("soft_preferences") or {})
    basic = dict(item.get("basic") or {})
    constraints = dict(item.get("constraints") or {})
    preferences = dict(item.get("preferences") or {})
    advanced_rules = dict(item.get("advanced_rules") or {})
    lcc_policy = resolve_lcc_policy(item)
    if not lcc_policy:
        lcc_policy = "any"
        if not quiet:
            safe_log(
                "[口径迁移] "
                f"订阅={item.get('name') or item.get('_index') or item.get('index') or '未知'} "
                "缺少lcc_policy，按any处理"
            )
    passenger_count, passengers = get_total_passengers(item)
    basic["passenger_count"] = passenger_count
    preferences["passenger_count"] = passenger_count
    if passengers:
        preferences["passengers"] = passengers
        soft_preferences["passengers"] = passengers
    soft_preferences["passenger_count"] = passenger_count
    explicit_allocation = find_explicit_cabin_allocation(
        item,
        hard_constraints,
        constraints,
        preferences,
        soft_preferences,
    )
    allocation_result = None
    if explicit_allocation is not None:
        allocation_result = validate_cabin_allocation(explicit_allocation, passengers)
        explicit_allocation = allocation_result["allocation"]
        for container in (hard_constraints, constraints):
            container["cabin_arrangement"] = "mixed"
            container["cabin_allocation"] = explicit_allocation
            container["business_seats"] = allocation_result["business_seats"]
            container["economy_seats"] = allocation_result["economy_seats"]
    notification_goals = normalize_notification_goals(
        item.get("notification_goals"),
        logger=None if quiet else safe_log,
    )
    return_date = item.get("return_date") or hard_constraints.get("return_date")
    same_day_round_trip = bool(
        hard_constraints.get("same_day_round_trip")
        or constraints.get("same_day_round_trip")
        or item.get("same_day_round_trip")
    )
    if same_day_round_trip and not return_date:
        return_date = item.get("depart_date", "")
    round_trip = _as_bool(item.get("round_trip", hard_constraints.get("round_trip", False))) or same_day_round_trip
    effective_time = _custom_time_preferences(item)
    if (effective_time.get("time_preference_mode") or effective_time.get("time_preference")) == "custom":
        sources = hard_constraints.get("time_window_sources") or soft_preferences.get("time_window_sources")
        if not isinstance(sources, dict) or not sources:
            sources = {axis: "legacy_unverified" for axis in (
                "departure", "arrival", "outbound_departure", "outbound_arrival",
                "return_departure", "return_arrival",
            )}
            hard_constraints["time_window_sources"] = {
                key: value for key, value in sources.items()
                if round_trip or key in {"departure", "arrival"}
            }
            soft_preferences["time_window_sources"] = dict(sources)
            hard_constraints["red_eye_policy_source"] = "legacy_unverified"
    origin_value = item.get("origin") or basic.get("origin") or ""
    destination_value = (
        item.get("destination")
        or basic.get("destination")
        or basic.get("dest")
        or ""
    )
    origin_info = resolve_location(origin_value)
    destination_info = resolve_location(destination_value)
    if origin_info.get("type") == "unknown" or destination_info.get("type") == "unknown":
        return _invalid_location_subscription(
            item,
            origin_value=origin_value,
            destination_value=destination_value,
            origin_info=origin_info,
            destination_info=destination_info,
        )
    # 旧订阅可能残留错误机场列表；全部机场必须由地点解析结果重新推导。
    origin_airports = _resolved_airport_codes(origin_info)
    destination_airports = _resolved_airport_codes(destination_info)
    if not origin_airports:
        raise ValueError(location_error_message("origin", origin_info))
    if not destination_airports:
        raise ValueError(location_error_message("destination", destination_info))
    origin_airports_active = _clean_airport_codes(
        item.get("origin_airports_active")
        or basic.get("origin_airports_active")
        or origin_airports
    )
    destination_airports_active = (
        _clean_airport_codes(
            item.get("destination_airports_active")
            or basic.get("destination_airports_active")
            or basic.get("dest_airports_active")
            or destination_airports
        )
    )
    origin_airports_active = [
        code for code in origin_airports_active if code in origin_airports
    ] or origin_airports
    destination_airports_active = [
        code for code in destination_airports_active if code in destination_airports
    ] or destination_airports
    explicit_route_type = (
        basic.get("route_type")
        or item.get("route_type")
        or constraints.get("route_type")
        or hard_constraints.get("route_type")
    )
    route_type = route_type_for(
        origin_airports_active[0],
        destination_airports_active[0],
        explicit_route_type,
    )
    basic["route_type"] = route_type
    constraints["route_type"] = route_type
    hard_constraints["route_type"] = route_type
    origin_airport_preference = hard_constraints.get(
        "origin_airport_preference", item.get("origin_airport_preference", "all")
    )
    if origin_airport_preference and origin_airport_preference != "all":
        preferred_origin = str(origin_airport_preference).strip().upper()
        if preferred_origin in origin_airports:
            origin_airports_active = [preferred_origin]

    legacy_budget = hard_constraints.get("budget", item.get("budget"))
    max_budget = hard_constraints.get(
        "max_budget", item.get("max_budget", legacy_budget)
    )
    max_budget_mode = hard_constraints.get(
        "max_budget_mode",
        item.get("max_budget_mode", "fixed" if max_budget else "none"),
    )
    target_price = soft_preferences.get("target_price", item.get("target_price"))
    target_price_mode = soft_preferences.get(
        "target_price_mode",
        item.get("target_price_mode", "fixed" if target_price else "auto"),
    )
    max_budget_scope = _normalize_price_scope(
        hard_constraints.get("max_budget_scope")
        or constraints.get("max_budget_scope")
        or preferences.get("max_budget_scope")
        or soft_preferences.get("max_budget_scope")
        or item.get("max_budget_scope")
        or item.get("budget_scope")
    )
    target_price_scope = _normalize_price_scope(
        hard_constraints.get("target_price_scope")
        or constraints.get("target_price_scope")
        or preferences.get("target_price_scope")
        or soft_preferences.get("target_price_scope")
        or item.get("target_price_scope")
        or max_budget_scope
    )
    cabin_arrangement = str(
        hard_constraints.get("cabin_arrangement")
        or constraints.get("cabin_arrangement")
        or item.get("cabin_arrangement")
        or "economy_all"
    ).strip()
    if allocation_result is not None or cabin_arrangement == "business_all":
        max_budget_scope = "all"
        target_price_scope = "all"
        for container in (hard_constraints, constraints, preferences, soft_preferences):
            container["budget_scope"] = "all"
            container["max_budget_scope"] = "all"
            container["target_price_scope"] = "all"
    transfer_policy = hard_constraints.get(
        "transfer_policy", item.get("transfer_policy", item.get("direct_only"))
    )
    red_eye_policy = hard_constraints.get(
        "red_eye_policy", item.get("red_eye_policy", item.get("red_eye"))
    )
    departure_time_policy = hard_constraints.get(
        "departure_time_policy",
        item.get(
            "departure_time_policy",
            _departure_policy_from_legacy(red_eye_policy),
        ),
    )
    arrival_time_policy = hard_constraints.get(
        "arrival_time_policy", item.get("arrival_time_policy", "any")
    )
    preferred_departure_slots = hard_constraints.get(
        "preferred_departure_slots", item.get("preferred_departure_slots")
    )
    preferred_arrival_slots = hard_constraints.get(
        "preferred_arrival_slots", item.get("preferred_arrival_slots")
    )
    departure_slots = hard_constraints.get("departure_slots", item.get("departure_slots"))
    arrival_slots = hard_constraints.get("arrival_slots", item.get("arrival_slots"))
    outbound_departure_slots = hard_constraints.get(
        "outbound_departure_slots", item.get("outbound_departure_slots")
    )
    outbound_arrival_slots = hard_constraints.get(
        "outbound_arrival_slots", item.get("outbound_arrival_slots")
    )
    return_departure_slots = hard_constraints.get(
        "return_departure_slots", item.get("return_departure_slots")
    )
    return_arrival_slots = hard_constraints.get(
        "return_arrival_slots", item.get("return_arrival_slots")
    )
    baggage = hard_constraints.get("baggage", item.get("need_baggage", "unknown"))
    refund_flexibility = soft_preferences.get(
        "refund_flexibility",
        hard_constraints.get("refund_flexibility", item.get("refund_flexibility", "unknown")),
    )
    exclude_airlines = soft_preferences.get(
        "exclude_airlines",
        hard_constraints.get("exclude_airlines", item.get("exclude_airlines", [])),
    )
    if isinstance(exclude_airlines, str):
        exclude_airlines = [
            value.strip()
            for value in exclude_airlines.replace("，", ",").split(",")
            if value.strip()
        ]

    hard_constraints_for_cabins = {
        **hard_constraints,
        **constraints,
        "passenger_count": passenger_count,
    }
    normalized = {
        "id": item.get("id"),
        "subscription_id": item.get("subscription_id"),
        "_index": item.get("_index", item.get("index")),
        "name": item.get("name") or "网页订阅",
        "origin": origin_info["value"],
        "origin_type": origin_info["type"],
        "origin_airports": origin_airports,
        "origin_airports_active": origin_airports_active,
        "origin_airport_preference": origin_airport_preference,
        "destination": destination_info["value"],
        "destination_type": destination_info["type"],
        "destination_airports": destination_airports,
        "destination_airports_active": destination_airports_active,
        "route_type": route_type,
        "monitor_mode": item.get("monitor_mode", "quick"),
        "depart_date": item.get("depart_date", ""),
        "budget": max_budget,
        "budget_mode": max_budget_mode,
        "max_budget": max_budget,
        "max_budget_mode": max_budget_mode,
        "target_price": target_price,
        "target_price_mode": target_price_mode,
        "budget_scope": max_budget_scope,
        "max_budget_scope": max_budget_scope,
        "target_price_scope": target_price_scope,
        "return_date": return_date,
        "round_trip": round_trip,
        "date_flexibility": item.get("date_flexibility", 0),
        "return_date_flexibility": item.get("return_date_flexibility", 0),
        "direct_only": _map_transfer_policy(transfer_policy),
        "transfer_policy": transfer_policy or "reasonable",
        "max_extra_duration_hours": hard_constraints.get(
            "max_extra_duration_hours", item.get("max_extra_duration_hours")
        ),
        "max_total_duration_hours": hard_constraints.get(
            "max_total_duration_hours", item.get("max_total_duration_hours")
        ),
        "red_eye": _map_red_eye_policy(red_eye_policy),
        "red_eye_policy": red_eye_policy or "not_allowed",
        "departure_time_policy": departure_time_policy,
        "arrival_time_policy": arrival_time_policy,
        "preferred_departure_slots": preferred_departure_slots,
        "preferred_arrival_slots": preferred_arrival_slots,
        "departure_slots": departure_slots,
        "arrival_slots": arrival_slots,
        "outbound_departure_slots": outbound_departure_slots,
        "outbound_arrival_slots": outbound_arrival_slots,
        "return_departure_slots": return_departure_slots,
        "return_arrival_slots": return_arrival_slots,
        "need_baggage": baggage,
        "refund_flexibility": refund_flexibility,
        "airline_policy": soft_preferences.get(
            "airline_policy",
            hard_constraints.get("airline_policy", item.get("airline_policy", "any")),
        ),
        "lcc_policy": str(lcc_policy).strip(),
        "exclude_airlines": exclude_airlines if isinstance(exclude_airlines, list) else [],
        "trip_type": soft_preferences.get("trip_type", item.get("trip_type", "tourism")),
        "companions": soft_preferences.get("companions", item.get("companions", "solo")),
        "price_sensitivity": soft_preferences.get(
            "price_sensitivity", item.get("price_sensitivity", "low")
        ),
        "trip_rigidity": soft_preferences.get(
            "trip_rigidity", item.get("trip_rigidity", "confirmed")
        ),
        "goals": _normalize_goals(notification_goals, item.get("goals", [])),
        "notification_goals": notification_goals,
        "basic": basic,
        "constraints": constraints,
        "preferences": preferences,
        "advanced_rules": advanced_rules,
        "hard_constraints": hard_constraints,
        "soft_preferences": soft_preferences,
        "mode": item.get("mode", "balanced"),
        "cabin_classes": (
            determine_cabins(hard_constraints_for_cabins)
            if allocation_result is not None
            else item.get("cabin_classes") or determine_cabins(hard_constraints_for_cabins)
        ),
        "priorities": item.get("priorities"),
    }
    if allocation_result is not None:
        normalized["cabin_allocation"] = explicit_allocation
    normalized = apply_default_rules(normalized)
    normalized["goals"] = _normalize_goals(
        normalized.get("notification_goals"), normalized.get("goals", [])
    )
    # R19：坏日期在进入采集计划之前拒收，计入加载失败，不再让整批在构建计划时中断。
    _check_planned_trip_dates(normalized)
    return normalized


def normalize_subscription(item: dict) -> dict:
    """Public wrapper used by web_form for immediate single-subscription runs."""
    return _normalize_subscription(item)


def _message_subject(html_content: str, fallback: str = "航班监控通知") -> str:
    text = re.sub(r"<[^>]+>", "", html_content or "").replace("&nbsp;", " ").strip()
    first_line = re.split(r"(?:<br>|\n)", text, maxsplit=1)[0].strip()
    return first_line[:100] if first_line else fallback


def _email_subject(html_content: str, route_info: dict) -> str:
    subject = _message_subject(html_content)
    target = route_info.get("target_price")
    try:
        target_value = float(target) if target else None
    except (TypeError, ValueError):
        target_value = None
    if target_value:
        if route_info.get("round_trip"):
            target_value *= 2
        subject = f"{subject} (理想¥{target_value:,.0f})"
    return subject[:120]


def _pythonanywhere_user() -> str:
    """实际上传账户；上传与查看目标核对共用同一取值(R8-2)。"""
    return os.environ.get("PYTHONANYWHERE_USER", "").strip() or "ljs96824"


def _save_result_for_page(
    subscription_id: str,
    html_content: str,
    payload: dict | None = None,
) -> dict:
    """保存详情快照并尝试同步 PA，返回发布回执(R8-2)。

    回执分别记录本地保存、上传结果与查看目标，再显式映射为 target_reached；
    只有 page_only 按 target_reached 判断送达，其他方式不受影响。
    """
    detail_url = (payload or {}).get("detail_url")
    pa_user = _pythonanywhere_user()
    canonical_id = canonical_detail_uuid(subscription_id)
    if canonical_id is None:
        safe_log(f"[详情存储拒绝] 非UUID订阅标识={subscription_id!r}")
        receipt = build_detail_publish_receipt(
            local_saved=False,
            upload=UPLOAD_NOT_ATTEMPTED,
            detail_url=detail_url,
            pa_user=pa_user,
            same_directory_check=lambda: False,
        )
        safe_log_json("[详情发布回执] ", receipt)
        return receipt
    payload_path = PAGE_PAYLOADS_DIR / f"{canonical_id}.json"
    record = {
        "subscription_id": canonical_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "html": html_content,
        "payload": payload or {},
    }
    try:
        check_json_nesting(record)
    except ValueError as exc:
        # R29：嵌套超过 MAX_JSON_NESTING 层的详情读回时按读不了(R26，详情页 404)，写了也用不上，因此不写、不上传、
        # 不建详情目录；与非 UUID 订阅标识被拒时同一条回执路径，上一份详情不动(R8-1)。
        safe_log(f"[详情存储拒绝] 订阅 {canonical_id} 的详情内容不写入: {exc}")
        receipt = build_detail_publish_receipt(
            local_saved=False,
            upload=UPLOAD_NOT_ATTEMPTED,
            detail_url=detail_url,
            pa_user=pa_user,
            same_directory_check=lambda: False,
        )
        safe_log_json("[详情发布回执] ", receipt)
        return receipt
    PAGE_PAYLOADS_DIR.mkdir(parents=True, exist_ok=True)
    # 详情是本轮完整生成的快照：先写同目录临时文件再替换，替换前失败不破坏上一份详情(R8-1)。
    write_text_atomic(
        payload_path,
        json.dumps(record, ensure_ascii=False, indent=2, default=str),
    )
    safe_log(f"[详情存储] 保存订阅 {canonical_id} 的payload到 {payload_path}")
    upload = UPLOAD_DECLINED
    try:
        if _upload_payload_to_pythonanywhere(payload_path) is True:
            upload = UPLOAD_SUCCEEDED
    except Exception as exc:
        upload = UPLOAD_ERROR
        safe_log(f"[详情同步失败] {type(exc).__name__}: {exc}")
        logging.warning(
            f"详情payload已本地保存但同步PythonAnywhere失败: {exc}",
            exc_info=True,
        )
    receipt = build_detail_publish_receipt(
        local_saved=True,
        upload=upload,
        detail_url=detail_url,
        pa_user=pa_user,
        same_directory_check=lambda: pa_same_directory(
            payload_path.parent,
            pa_payload_directory(PYTHONANYWHERE_PAYLOAD_PATH, pa_user),
        ),
    )
    safe_log_json("[详情发布回执] ", receipt)
    return receipt


def _upload_payload_to_pythonanywhere(payload_path: Path) -> bool:
    if os.environ.get("NO_LIVE_API") == "1":
        safe_log("[详情同步] NO_LIVE_API=1，已阻止真实 PythonAnywhere 上传")
        return False
    if httpx is None:
        print("[详情同步] 未安装httpx,跳过远程payload同步")
        return False
    token = os.environ.get("PYTHONANYWHERE_TOKEN", "").strip()
    user = _pythonanywhere_user()
    if not token or token.lower() in {"token", "your_token"} or "your" in token.lower():
        print("[详情同步] 未配置PYTHONANYWHERE_TOKEN,跳过远程payload同步")
        return False
    remote_path = PYTHONANYWHERE_PAYLOAD_PATH.format(user=user, filename=payload_path.name)
    url = f"https://www.pythonanywhere.com/api/v0/user/{user}/files/path{remote_path}"
    with payload_path.open("rb") as file_obj:
        response = httpx.post(
            url,
            headers={"Authorization": f"Token {token}"},
            files={"content": (payload_path.name, file_obj, "application/json")},
            timeout=30,
        )
    response.raise_for_status()
    print(f"[详情同步] 已上传payload到PythonAnywhere: {remote_path}")
    return True


def _fallback_cache_path(origins: list[str], dests: list[str], date_str: str, cabin_classes=None) -> Path:
    cache_dir = DATA_DIR / "cache"
    cache_dir.mkdir(exist_ok=True)
    cabin_key = "_".join(cabin_classes or []) if isinstance(cabin_classes, list) else str(cabin_classes or "economy")
    raw = f"same_day_fallback_{'-'.join(origins)}_{'-'.join(dests)}_{date_str}_{cabin_key}"
    return cache_dir / f"{sanitize_filename(raw)}.json"


def _fresh_cached_flights(path: Path, max_age_hours: int = 6) -> list[dict] | None:
    if not path.exists():
        return None
    try:
        # R27：解析口径同 read_json(R25)，嵌套超过 MAX_JSON_NESTING 层的缓存同样按读取失败处理；
        # 其余读不了的情况(含非法 UTF-8、超长整数与解析时嵌套过深)原本已由下方 except Exception 接住。
        cached = parse_json_text(path.read_text(encoding="utf-8"))
        updated_at = datetime.fromisoformat(str(cached.get("updated_at")))
        if timedelta(0) <= datetime.now() - updated_at <= timedelta(hours=max_age_hours):
            print(f"[当天往返备选] 使用缓存 {path}")
            return cached.get("flights") or []
    except Exception as exc:
        print(f"[当天往返备选] 缓存读取失败: {exc}")
    return None


def _collect_same_day_fallback_flights(
    agg,
    origins: list[str],
    dests: list[str],
    date_str: str,
    cabin_classes=None,
    route_type: str | None = None,
    passengers=None,
    request_reason: str | None = None,
) -> list[dict]:
    cache_path = _fallback_cache_path(origins, dests, date_str, cabin_classes)
    direction = "return" if request_reason == "次日返程备选" else "outbound"
    fallbacks = {}
    if agg is not None:
        fallbacks = getattr(agg, "last_same_day_fallback_coverage", {})
        if not isinstance(fallbacks, dict):
            fallbacks = {}
        agg.last_same_day_fallback_coverage = fallbacks
    cached = _fresh_cached_flights(cache_path)
    if cached is not None:
        info = parse_json_text(cache_path.read_text(encoding="utf-8"))
        fallbacks[date_str] = info.get("airport_coverage") or {
            "direction": direction, "depart_date": date_str,
            "planned_pairs": [list(p) for p in _airport_matrix_pairs(origins, dests)],
            "planned_pair_count": len(set(origins)) * len(set(dests)),
            "covered_pair_count": 0, "complete": False,
            "reason": "既有备选缓存未记录完整机场覆盖范围",
        }
        return cached
    data = collect_for_airport_matrix(
        agg,
        origins,
        dests,
        date_str,
        cabin_classes=cabin_classes,
        route_type=route_type,
        passengers=passengers,
        request_reason=request_reason,
        direction=direction,
    )
    fallbacks[date_str] = _leg_airport_coverage(agg, data, direction)
    flights = [
        _normalize_detail_flight(flight, flight.get("data_source") or flight.get("source"))
        for flight in (data or {}).get("flights", [])
    ]
    flights = _filter_data_to_airports({"flights": flights}, origins, dests).get("flights", [])
    flights = [flight for flight in flights if _valid_price(flight.get("price"))]
    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "date": date_str,
        "flights": flights,
    }
    if fallbacks[date_str]:
        payload["airport_coverage"] = fallbacks[date_str]
    try:
        check_json_nesting(payload)
    except ValueError as exc:
        # R28：读回时按缓存读取失败处理(R27)的内容不写入；本轮照常使用这批航班，原有文件不动。
        print(f"[当天往返备选] 不写入缓存 {cache_path}: {exc}")
        return flights
    # R31：先写同目录临时文件再替换，写到一半失败时原有缓存文件不动，临时文件随即删除(删除失败或进程被强行结束时可能残留)；
    # 异常照旧由调用方接住。
    write_text_atomic(
        cache_path,
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
    )
    print(f"[当天往返备选] 已缓存 {len(flights)} 个航班到 {cache_path}")
    return flights


def _subscription_identifier(sub: dict, route: str) -> str:
    for value in (
        sub.get("subscription_id"),
        sub.get("id"),
        sub.get("_index"),
    ):
        if value is not None and str(value).strip():
            return str(value)
    return f"{route}|{sub.get('depart_date', '')}|{sub.get('return_date', '')}"


def delivery_payload_with_detail_token(payload: dict, **kwargs) -> dict:
    delivery_receipts.take_attempt()
    factual = delivery_receipts.strip_detail_token_from_payload(payload)
    delivery_receipts.begin_attempt(factual, factual)
    return _raw_delivery_payload_with_detail_token(factual, **kwargs)


def page_only_delivered(receipt: dict) -> bool:
    delivery_receipts.take_attempt()
    return _raw_page_only_delivered(receipt)


def _receipt_path_for_delivery():
    path = Path(DELIVERY_RECEIPTS_PATH).resolve()
    if path != (DATA_DIR / "delivery_receipts.json").resolve():
        return path
    if (
        os.environ.get("NO_LIVE_API") != "1"
        and Path(storage.DB_PATH).resolve() == (DATA_DIR / "prices.db").resolve()
        and not isinstance(persist_notification_payload, Mock)
        and not isinstance(_save_result_for_page, Mock)
    ):
        return path
    return None


def _snapshot_namespace():
    return f"{Path(storage.DB_PATH).resolve()}|{Path(plan_tracker.DEFAULT_DATA_DIR).resolve()}"


def _subscription_delivery_version_for_receipt(sub):
    return delivery_receipts.subscription_delivery_version(sub, normalizer=_normalize_subscription)


def _safe_delivery_print(*args, **kwargs):
    try:
        print(*args, **kwargs)
    except Exception:
        pass


def _log_delivery_channels(sub, route, method, email_sent, pushplus_sent, *, aborted=None, error_channel=None) -> None:
    """分渠道记录投递结果：None=本轮未尝试该渠道，False=已尝试但未被受理，True=已被受理。

    发送函数被调用后抛错时，该渠道记 False，并追加 <渠道>_error=异常类型：请求可能已发出，
    对端是否收到无法确认；本轮不重发，返回值规则不变。渲染等发送前步骤抛错时该渠道仍为 None，不追加此字段。
    """
    frame = delivery_receipts.take_attempt()
    if method not in (None, "page_only") and frame:
        try:
            payload = frame["raw_payload"]
            title = f"【{payload.get('push_type', '价格提醒')}】{payload.get('route', route)}"
            if payload.get("phase_label"):
                title += f" {payload['phase_label']}"
            event = delivery_receipts.new_event(
                frame, subscription_id=_subscription_identifier(sub, route),
                subscription_label=_subscription_label(sub), route=route, method=method,
                recipient_email=normalize_notification_goals(sub.get("notification_goals"))["email"],
                notification_goals=sub.get("notification_goals"),
                delivery_version=_subscription_delivery_version_for_receipt(sub),
                pushplus_title=title, email_sent=email_sent, pushplus_sent=pushplus_sent,
                aborted=aborted, error_channel=error_channel,
            )
            if event is not None:
                delivery_receipts.store_event(event, _receipt_path_for_delivery(), namespace=_snapshot_namespace())
        except Exception as exc:
            try:
                safe_log(f"[渠道回执] 记录失败 原因={type(exc).__name__}")
            except Exception:
                pass
    try:
        record = {
            "subscription": _subscription_label(sub),
            "route": route,
            "method": method,
            "email_sent": email_sent,
            "pushplus_sent": pushplus_sent,
            "any_sent": bool(email_sent or pushplus_sent),
        }
        if aborted:
            record["aborted"] = aborted
            if error_channel:
                record[f"{error_channel}_error"] = aborted
        safe_log_json("[推送渠道] ", record)
    except Exception as exc:
        _safe_delivery_print(f"[推送渠道] 记录失败: {type(exc).__name__}")


def _persist_delivered_payload(payload: dict, route: str) -> bool:
    """渠道受理后保存推送快照；存档失败只记录，不改变已发送结论。"""
    try:
        namespace = _snapshot_namespace()
        with delivery_receipts.snapshot_transaction():
            if not delivery_receipts.precheck_snapshot_baseline(namespace=namespace):
                try:
                    safe_log("[渠道回执] 跳过过期代次或存储目标不符的比较基线")
                except Exception:
                    pass
                return False
            persisted = persist_notification_payload(payload)
            # Legacy persistence hooks report success by returning None.
            actual_persisted = persisted is not False
            if not actual_persisted:
                delivery_receipts.mark_snapshot(False)
                return False
            try:
                delivery_receipts.mark_snapshot(True, namespace=namespace)
            except Exception as exc:
                try:
                    safe_log(f"[渠道回执] 更新存档标记失败 原因={type(exc).__name__}")
                except Exception:
                    pass
    except Exception as exc:
        delivery_receipts.mark_snapshot(False)
        _safe_delivery_print(f"[推送存档失败] {type(exc).__name__}: {exc}")
        _safe_delivery_print(traceback.format_exc())
        try:
            logging.warning(f"{route} 推送已发送但存档失败: {exc}", exc_info=True)
        except Exception:
            pass
        return False
    return True


def _receipt_subscription(event, subscriptions):
    for index, sub in enumerate(subscriptions):
        if not isinstance(sub, dict):
            continue
        identified = {**sub, "_index": sub.get("_index", index)}
        if _subscription_identifier(identified, event["route"]) == event["subscription_id"]:
            return sub
    return None


def _compensation_termination(events, index, channel, current_sub, now_iso):
    """Return terminal audit fields, or the original privacy level if eligible."""
    if current_sub is None or str(current_sub.get("status", "active")).strip().lower() == "deleted":
        return dict(compensation_state="cancelled", reason_code="cancelled_subscription_deleted")
    if (str(current_sub.get("status", "active")).strip().lower() != "active"
            or current_sub.get("enabled") is False or current_sub.get("paused") is True):
        return dict(compensation_state="cancelled", reason_code="cancelled_subscription_paused")

    raw_goals = current_sub.get("notification_goals")
    event = events[index]
    if raw_goals is not None and not isinstance(raw_goals, Mapping):
        return delivery_receipts.compensation_privacy_termination(event, raw_goals)
    goals = normalize_notification_goals({
        key: value for key, value in (raw_goals or {}).items()
        if key not in ("privacy_level", "notification_privacy_level")
    })
    method = goals["method"]
    if method not in (channel, "both"):
        return dict(compensation_state="cancelled", reason_code="cancelled_channel_disabled",
                    observed_method=method)

    state = event["channels"][channel]
    recorded = state.get("recipient_fingerprint")
    if channel == "email":
        if recorded is None:
            recorded = delivery_receipts.email_recipient_fingerprint(event.get("recipient_email"))
        current = delivery_receipts.email_recipient_fingerprint(goals.get("email"))
    else:
        current = delivery_receipts.pushplus_recipient_fingerprint(raw_goals)
    if recorded is not None and recorded != current:
        return dict(compensation_state="cancelled", reason_code="cancelled_recipient_changed",
                    current_recipient_fingerprint=current)

    if "delivery_version" in event or "delivery_version_error" in event:
        decision = delivery_receipts.compensation_version_termination(
            event, _subscription_delivery_version_for_receipt(current_sub),
        )
        if decision is not None:
            if decision.get("version_error") == "event_invalid":
                delivery_receipts.invalidate_delivery_version(event)
            return decision

    newer = delivery_receipts.newer_event(events, index)
    if newer is not None:
        return dict(compensation_state="superseded", reason_code="superseded_by_newer_event",
                    superseded_by_event_id=newer["event_id"])
    if delivery_receipts.event_expired(event, now_iso):
        return dict(compensation_state="expired", reason_code="expired_ttl")
    return delivery_receipts.compensation_privacy_termination(event, raw_goals)


def _revalidate_compensation_claim(path, subscriptions_path, claim, summary):
    """Check ownership and policy under one short lock; never render or send inside it."""
    claimed, channel, _, attempt_id, previous = claim
    with file_lock(path):
        ledger = delivery_receipts.read_ledger(path)
        events = ledger["events"]
        index = delivery_receipts.receipt_index(events, claimed["event_id"])
        state = events[index]["channels"].get(channel) if index is not None else None
        if (not state or not attempt_id or state.get("claim_attempt_id") != attempt_id
                or state.get("compensation_state") != "manual_review_blocked"
                or state.get("reason_code") != "compensation_in_progress"):
            summary["claim_conflicts"] += 1
            return None

        event = events[index]
        stamp = delivery_receipts.timestamp()
        try:
            require_subscriptions_file(subscriptions_path)
            subscriptions = read_json(subscriptions_path)
            if not isinstance(subscriptions, list):
                raise ValueError("Invalid subscriptions for channel compensation")
            current = _receipt_subscription(event, subscriptions)
        except Exception:
            decision = dict(compensation_state="cancelled", reason_code="cancelled_recheck_unavailable")
        else:
            decision = _compensation_termination(events, index, channel, current, stamp)
            # A replaced receipt stamp is not an ordinary subscription edit.
            if ("delivery_version_error" in event
                    or ("delivery_version" in event) != ("delivery_version" in claimed)
                    or event.get("delivery_version") != claimed.get("delivery_version")):
                delivery_receipts.invalidate_delivery_version(event)
                decision = dict(compensation_state="cancelled",
                                reason_code="cancelled_subscription_version_invalid",
                                version_error="snapshot_changed", event_delivery_version=None,
                                current_delivery_version=None)
            elif isinstance(decision, str):
                if (event["delivery_payload"] == claimed["delivery_payload"]
                        and event.get("privacy_level") == claimed.get("privacy_level")):
                    return decision
                decision = dict(compensation_state="cancelled", reason_code="cancelled_privacy_invalid",
                                privacy_error="snapshot_changed", event_privacy_level=None,
                                current_privacy_level=None)

        outcome = delivery_receipts.abort_unstarted_claim(
            ledger, event_id=event["event_id"], channel=channel, attempt_id=attempt_id,
            previous=previous, terminal=decision, now_iso=stamp,
        )
        if outcome["committed"]:
            delivery_receipts.write_ledger(path, ledger)
        summary[outcome["summary_key"]] += 1
        return None


def _retry_receipt_channel(path, subscriptions_path, claim, summary):
    """None means revalidation already handled a cancellation or lost claim."""
    event, channel, current_sub, _, _ = claim
    level = _revalidate_compensation_claim(path, subscriptions_path, claim, summary)
    if level is None:
        return None
    payload = delivery_receipts.strip_detail_token_from_payload(event["delivery_payload"])
    payload["notification_privacy_level"] = level
    if level != "minimal":
        payload = _raw_delivery_payload_with_detail_token(payload)
    with delivery_receipts.retry_attempt() as outcomes:
        try:
            if channel == "email":
                email = str((current_sub.get("notification_goals") or {}).get("email") or "").strip()
                if not email:
                    return "rejected", "missing_recipient", None
                subject, html, *images = render_email(payload)
            else:
                content = render_pushplus_sections(payload)
        except Exception as exc:
            return "not_attempted", "content_prepare_error", type(exc).__name__

        if _revalidate_compensation_claim(path, subscriptions_path, claim, summary) is None:
            return None
        # Dispatch starts here. An unknown outcome must retain the reserved attempt.
        try:
            if channel == "email":
                accepted = send_email(email, subject, html, images[0] if images else {})
            else:
                accepted = send(content, title=event["pushplus_title"])
        except Exception as exc:
            error_type = type(exc).__name__
            observed = outcomes.get(channel)
            if observed is not None:
                return observed["status"], observed["reason_code"], observed["error_type"]
            if error_type in delivery_receipts.UNKNOWN_ERRORS:
                return "timeout_unknown", "dispatch_interrupted", error_type
            return "rejected", "dispatch_rejected", error_type
        observed = outcomes.get(channel, {})
        status = "accepted" if accepted else observed.get("status", "rejected")
        return status, observed.get("reason_code", status), observed.get("error_type")


def _next_pending_channel(events, visited, summary, issues):
    for index, event in enumerate(events):
        if index in issues:
            # Corrupt IDs are neither unique nor necessarily hashable.
            key = (index, "corrupt")
            if key not in visited:
                visited.add(key)
                summary["corrupt_entries"] += 1
                if delivery_receipts.has_blocked_channel(event):
                    summary["blocked"] += 1
                event_id = event.get("event_id") if isinstance(event, dict) else None
                # Only expose IDs in the native uuid4().hex format.
                safe_id = (event_id if isinstance(event_id, str) and len(event_id) == 32
                           and all(c in "0123456789abcdef" for c in event_id) else None)
                try:
                    safe_log_json("[渠道补偿][坏回执隔离] ", dict(index=index, event_id=safe_id, reason=issues[index]))
                except Exception:
                    pass
            continue
        for channel in delivery_receipts.CHANNELS:
            key = (event["event_id"], channel)
            if key in visited:
                continue
            visited.add(key)
            state = event["channels"][channel]
            if delivery_receipts.is_manual_review_blocked(state):
                summary["blocked"] += 1
            elif state["compensation_state"] == "exhausted":
                summary["exhausted"] += 1
            elif state["compensation_state"] == "pending" and state["status"] in {"rejected", "not_attempted"}:
                return index, channel
    return None


def _claim_next_compensation(path, subscriptions_path, visited, summary):
    """Recheck one channel at a time, including siblings of a previously sent channel."""
    while True:
        with file_lock(path):
            ledger = delivery_receipts.read_ledger(path)
            events = ledger["events"]
            issues = delivery_receipts.receipt_issues(events)
            active = sum(delivery_receipts.has_blocked_channel(e) if i in issues
                         else delivery_receipts.is_active_event(e) for i, e in enumerate(events))
            summary.update(active_unresolved=active, capacity_overflow=active > delivery_receipts.MAX_STORED_EVENTS)
            pending = _next_pending_channel(events, visited, summary, issues)
            if pending is None:
                return None
            index, channel = pending
            event = events[index]
            state = event["channels"][channel]
            if state["compensation_attempts"] >= delivery_receipts.MAX_COMPENSATION_ATTEMPTS:
                stamp = delivery_receipts.timestamp()
                state["compensation_state"] = "exhausted"
            else:
                summary["checked"] += 1
                # Read the atomic subscription file without taking a second file lock.
                require_subscriptions_file(subscriptions_path)
                subscriptions = read_json(subscriptions_path)
                if not isinstance(subscriptions, list):
                    raise ValueError("Invalid subscriptions for channel compensation")
                current_sub = _receipt_subscription(event, subscriptions)
                stamp = delivery_receipts.timestamp()
                decision = _compensation_termination(events, index, channel, current_sub, stamp)
                if isinstance(decision, str):
                    previous = copy.deepcopy(state)
                    attempt_id = delivery_receipts.claim_channel_attempt(
                        ledger, event_id=event["event_id"], channel=channel, now_iso=stamp,
                    )
                    delivery_receipts.write_ledger(path, ledger)
                    return copy.deepcopy(event), channel, copy.deepcopy(current_sub), attempt_id, previous
                state.update(decision, terminated_at=stamp)
            event["updated_at"] = stamp
            summary[state["compensation_state"]] += 1
            delivery_receipts.rebalance_ledger(ledger, now_iso=stamp)
            delivery_receipts.write_ledger(path, ledger)


def _advance_compensation_baseline(path, ledger, event, summary):
    guard = delivery_receipts.evaluate_baseline_guard(ledger, event, now_iso=delivery_receipts.timestamp())
    if not guard["allowed"]:
        event.update(baseline_guard=guard["audit"], updated_at=guard["audit"]["checked_at"])
        summary["stale_baseline_skipped"] += 1
        return
    # Make acceptance durable before writing local baselines. Do not reuse an outer snapshot context.
    delivery_receipts.write_ledger(path, ledger)
    with delivery_receipts.retry_attempt():
        payload = delivery_receipts.strip_detail_token_from_payload(event["delivery_payload"])
        if _persist_delivered_payload(payload, event["route"]):
            delivery_receipts.record_baseline_persisted(ledger, event, now_iso=delivery_receipts.timestamp())


def compensate_pending_notifications(receipts_path=None, subscriptions_path=None):
    summary = dict(checked=0, compensated=0, still_pending=0, blocked=0, exhausted=0,
                   cancelled=0, expired=0, superseded=0, stale_baseline_skipped=0,
                   claim_conflicts=0, active_unresolved=0, capacity_overflow=False, corrupt_entries=0)
    path = Path(DELIVERY_RECEIPTS_PATH if receipts_path is None else receipts_path).resolve()
    if path == (DATA_DIR / "delivery_receipts.json").resolve() and os.environ.get("NO_LIVE_API") == "1":
        return summary
    if not path.exists():
        return summary
    subscriptions_path = Path(SUBSCRIPTIONS_PATH if subscriptions_path is None else subscriptions_path)
    visited: set[tuple[str | int, str]] = set()
    while (claim := _claim_next_compensation(path, subscriptions_path, visited, summary)) is not None:
        claimed_event, channel, _, attempt_id, _ = claim
        result = _retry_receipt_channel(path, subscriptions_path, claim, summary)
        if result is None:
            continue
        status, reason, error = result
        with file_lock(path):
            ledger = delivery_receipts.read_ledger(path)
            outcome = delivery_receipts.commit_channel_attempt(
                ledger, event_id=claimed_event["event_id"], channel=channel, attempt_id=attempt_id,
                status=status, reason_code=reason, error_type=error, now_iso=delivery_receipts.timestamp(),
            )
            summary[outcome["summary_key"]] += 1
            if not outcome["committed"]:
                continue
            event = outcome["event"]
            if status == "accepted" and event.get("snapshot_persisted") is False:
                _advance_compensation_baseline(path, ledger, event, summary)
            cap = delivery_receipts.rebalance_ledger(ledger, now_iso=delivery_receipts.timestamp())
            summary.update(active_unresolved=cap["active_count"], capacity_overflow=cap["overflow"])
            delivery_receipts.write_ledger(path, ledger)
    try:
        safe_log_json("[渠道补偿] ", summary)
    except Exception:
        pass
    return summary


def _deliver_notification(sub: dict, route: str, message_kwargs: dict) -> bool:
    method = None
    email_sent = None
    pushplus_sent = None
    sending = None  # 正在调用其发送函数的渠道；调用返回后清空
    payload = None
    persist_attempted = False
    try:
        notification_goals = normalize_notification_goals(sub.get("notification_goals"))
        method = notification_goals["method"]
        email = notification_goals["email"]
        subscription_id = _subscription_identifier(sub, route)
        route_info = dict(message_kwargs.get("route_info") or {})
        route_info["subscription_id"] = subscription_id
        message_kwargs = {**message_kwargs, "route_info": route_info}

        print("[推送] 开始构建payload")
        analysis = message_kwargs.get("analysis_result") or {}
        use_local = (analysis.get("budget_strategy") == "low_price_alert"
                     and (analysis.get("low_price_alert_context") or {}).get("state") == "triggered"
                     and not analysis.get("collection_failures") and route_info.get("processing_phase") != "return_only")
        builder = build_local_low_price_payload if use_local else build_notification_payload
        payload = builder(
            analysis_result=message_kwargs.get("analysis_result"),
            outbound_analysis=message_kwargs.get("outbound_analysis"),
            return_analysis=message_kwargs.get("return_analysis"),
            route_info=route_info,
            subscription=sub,
            price_history=route_info.get("lowest_price_history"),
            source_stats=message_kwargs.get("source_stats"),
            price_insights=message_kwargs.get("price_insights"),
        )
        feedback_ack = feedback_acknowledgement(subscription_id)
        if feedback_ack:
            payload["feedback_ack"] = feedback_ack
        delivery_payload = delivery_payload_with_detail_token(payload)
        print("[推送] payload构建完成")

        print("[推送] 开始渲染邮件/详情HTML")
        if method in {"email", "both"}:
            print("[推送] 邮件方式已启用，开始生成折线图PNG/邮件HTML")
            email_rendered = render_email(delivery_payload)
            if len(email_rendered) == 3:
                subject, full_html, inline_images = email_rendered
            else:
                subject, full_html = email_rendered
                inline_images = {}
        else:
            print("[推送] 未选择邮件方式，跳过折线图PNG/邮件HTML")
        print("[推送] 邮件/详情HTML渲染完成")
        detail_html = render_detail_html(payload)
        page_receipt = _save_result_for_page(subscription_id, detail_html, payload)

        if method == "page_only":
            # R8-2：仅页面查看按详情是否到达查看目标判断，不再以本地保存代替。
            delivered = page_only_delivered(page_receipt)
            if delivered:
                print("[推送] 用户选择仅页面查看，详情已到达查看目标")
            else:
                print("[推送] 用户选择仅页面查看，详情未到达查看目标，按未送达处理")
            return delivered

        if method in {"email", "both"}:
            email_sent = False
            if not email:
                print("[邮件] 用户选择邮箱推送但未填写邮箱")
            else:
                print("[推送] 开始发送邮件")
                sending = "email"
                email_sent = bool(send_email(
                    email,
                    subject,
                    full_html,
                    inline_images,
                ))
                sending = None
                print(f"[推送] 邮件发送完成: email_sent={email_sent}")

        if method in {"pushplus", "both"}:
            print("[推送] 开始渲染PushPlus短版")
            push_content = render_pushplus_sections(delivery_payload)
            print("[推送] PushPlus短版渲染完成，开始发送")
            pushplus_sent = False
            sending = "pushplus"
            pushplus_sent = bool(send(
                push_content,
                title=f"【{payload.get('push_type', '价格提醒')}】{payload.get('route', route)}" + (f" {payload['phase_label']}" if payload.get("phase_label") else ""),
            ))
            sending = None
            print(f"[推送] PushPlus发送完成: pushplus_sent={pushplus_sent}")

        if method not in {"email", "pushplus", "both", "page_only"}:
            print(f"[推送] 未识别的推送方式 {method!r}，按PushPlus兜底")
            push_content = render_pushplus_sections(delivery_payload)
            pushplus_sent = False
            sending = "pushplus"
            pushplus_sent = bool(send(
                push_content,
                title=f"【{payload.get('push_type', '价格提醒')}】{payload.get('route', route)}" + (f" {payload['phase_label']}" if payload.get("phase_label") else ""),
            ))
            sending = None
            print(f"[推送] 兜底PushPlus发送完成: pushplus_sent={pushplus_sent}")

        sent = bool(email_sent or pushplus_sent)
        _log_delivery_channels(sub, route, method, email_sent, pushplus_sent)
        if sent:
            persist_attempted = True
            _safe_delivery_print("[推送] 开始保存推送payload/页面详情")
            _persist_delivered_payload(payload, route)
            print("[推送] 发送完成")
        else:
            _safe_delivery_print(f"[推送] 发送结果为False，method={method}, email={'yes' if email else 'no'}")

        return sent
    except Exception as e:
        _log_delivery_channels(sub, route, method, email_sent, pushplus_sent, aborted=type(e).__name__,
                               error_channel=sending)
        if (email_sent or pushplus_sent) and not persist_attempted:
            persist_attempted = True
            _safe_delivery_print("[推送] 开始保存推送payload/页面详情")
            _persist_delivered_payload(payload, route)
        _safe_delivery_print(f"[推送失败] {type(e).__name__}: {e}")
        _safe_delivery_print(traceback.format_exc())
        if not (email_sent or pushplus_sent):
            return False
        _safe_delivery_print("[推送] 中断前已有渠道受理，按已发送处理")
        return True


def _paused_route_label(item: dict) -> str:
    """暂停订阅跳过行的航线标签(R15)。

    端点只取非空字符串：先看顶层，再看对象型 basic；basic 不是对象时不读取，取不到的端点记"未知"。
    只用于打印，不参与采集与失败计数，不输出整条记录或损坏字段。
    """
    basic = item.get("basic")
    nested = basic if isinstance(basic, dict) else {}

    def endpoint(key: str) -> str:
        for value in (item.get(key), nested.get(key)):
            if isinstance(value, str) and value:
                return value
        return "未知"

    return f"{endpoint('origin')}→{endpoint('destination')}"


def load_file_subscriptions(*, failures: list | None = None) -> list[dict]:
    """读取本地订阅。failures 为列表时，规范化失败或不是对象而跳过的订阅({"id", "error"})会追加进去，供批次汇总计数。

    文件缺失抛出 SubscriptionInputMissing，不再当作空列表(R9-1)；合法的 [] 仍返回空列表。
    """
    require_subscriptions_file(SUBSCRIPTIONS_PATH)
    subscriptions = read_json(SUBSCRIPTIONS_PATH)
    if not isinstance(subscriptions, list):
        message = "subscriptions.json 格式错误，应为订阅数组"
        logging.error(message)
        raise ValueError(message)

    active = []
    skipped = []
    for index, item in enumerate(subscriptions):
        if not isinstance(item, dict):
            # R12：非对象条目不参与采集，但按数组位置计入加载失败；不打印原内容，不改写文件。
            label = f"#{index}"
            kind = type(item).__name__
            skipped.append({"id": label, "error": f"not_object:{kind}"})
            print(f"[订阅跳过] 订阅{label} 不是对象({kind})，已计入加载失败")
            logging.warning(f"订阅{label} 不是对象({kind})，已跳过")
            continue
        if item.get("status", "active") != "active":
            # R15：暂停记录的跳过行不得因损坏字段中断整批加载；暂停记录仍不采集、不计失败。
            route = _paused_route_label(item)
            sub_id = item.get("id") or item.get("index") or item.get("_index") or index
            print(f"[跳过] 订阅已暂停: {sub_id} {route}")
            continue
        try:
            if not item.get("_index"):
                item = {**item, "_index": index}
            active.append(_normalize_subscription(item))
        except Exception as exc:
            sub_id = item.get("id") or item.get("index") or item.get("_index") or "未知"
            skipped.append({"id": sub_id, "error": str(exc)})
            print(f"[订阅跳过] 订阅{sub_id} 规范化失败: {exc}")
            logging.warning(f"订阅{sub_id} 规范化失败，已跳过: {exc}")
            continue
    if skipped:
        print(f"[订阅汇总] 跳过{len(skipped)}条无效订阅,正常处理{len(active)}条")
        if failures is not None:
            failures.extend(skipped)
    return [
        sub
        for sub in active
        if sub.get("validation_status") == "invalid"
        or (sub.get("origin") and sub.get("destination") and sub.get("depart_date"))
    ]


def _reference_cabin_classes(sub: dict | None) -> list[str]:
    """日历、弹性日期与备选只采经济舱；商务舱仅限主日期对。"""
    cabins = (sub or {}).get("cabin_classes") or ["economy"]
    if isinstance(cabins, str):
        cabins = [cabins]
    return ["economy"] if "economy" in cabins else [str(cabins[0])]


def subscription_preferences(sub: dict) -> dict:
    soft = sub.get("soft_preferences") or {}
    preferences = sub.get("preferences") or {}
    basic = sub.get("basic") or {}
    hard = sub.get("hard_constraints") or {}
    constraints = sub.get("constraints") or {}
    refund_flexibility, companions = refund_change_preferences(sub)
    need_baggage = next((value for value in (
        sub.get("need_baggage"), sub.get("baggage"),
        hard.get("baggage"), hard.get("need_baggage"),
        constraints.get("baggage"), constraints.get("need_baggage"),
        preferences.get("need_baggage"), preferences.get("baggage"),
        soft.get("need_baggage"), soft.get("baggage"),
    ) if value not in (None, "")), "unknown")
    travel_scenarios = soft.get("travel_scenarios") or sub.get("travel_scenarios")
    if isinstance(travel_scenarios, str):
        travel_scenarios = [item.strip() for item in travel_scenarios.split(",") if item.strip()]
    if not travel_scenarios:
        travel_scenario = soft.get("travel_scenario") or sub.get("travel_scenario")
        travel_scenarios = [travel_scenario] if travel_scenario else []
    return {
        "direct_only": sub.get("direct_only", "flexible"),
        "transfer_policy": sub.get("transfer_policy", "reasonable"),
        "red_eye": sub.get("red_eye", "reject"),
        "red_eye_policy": sub.get("red_eye_policy", "not_allowed"),
        "departure_time_policy": sub.get("departure_time_policy", "after_06"),
        "arrival_time_policy": sub.get("arrival_time_policy", "any"),
        "preferred_departure_slots": sub.get("preferred_departure_slots"),
        "preferred_arrival_slots": sub.get("preferred_arrival_slots"),
        "departure_slots": sub.get("departure_slots"),
        "arrival_slots": sub.get("arrival_slots"),
        "outbound_departure_slots": sub.get("outbound_departure_slots"),
        "outbound_arrival_slots": sub.get("outbound_arrival_slots"),
        "return_departure_slots": sub.get("return_departure_slots"),
        "return_arrival_slots": sub.get("return_arrival_slots"),
        "need_baggage": need_baggage,
        "refund_flexibility": refund_flexibility,
        **({"companion_constraints": companions} if companions else {}),
        "trip_type": sub.get("trip_type", "tourism"),
        "companions": sub.get("companions", "solo"),
        "passengers": preferences.get("passengers"),
        "passenger_count": basic.get("passenger_count") or preferences.get("passenger_count"),
        "travel_scenario": (travel_scenarios[0] if travel_scenarios else "personal"),
        "travel_scenarios": travel_scenarios or ["personal"],
        "price_sensitivity": sub.get("price_sensitivity", "low"),
        "trip_rigidity": sub.get("trip_rigidity", "confirmed"),
        "goals": sub.get("goals", []),
        "budget": sub.get("budget"),
        "budget_mode": sub.get("budget_mode", "fixed"),
        "max_budget": sub.get("max_budget"),
        "max_budget_mode": sub.get("max_budget_mode", "none"),
        "target_price": sub.get("target_price"),
        "target_price_mode": sub.get("target_price_mode", "auto"),
        "budget_scope": sub.get("budget_scope", "per_person"),
        "max_budget_scope": sub.get("max_budget_scope", sub.get("budget_scope", "per_person")),
        "target_price_scope": sub.get("target_price_scope", sub.get("budget_scope", "per_person")),
        "date_flexibility": sub.get("date_flexibility", 0),
        "round_trip": sub.get("round_trip", False),
        "return_date": sub.get("return_date"),
        "return_date_flexibility": sub.get("return_date_flexibility", 0),
        "same_day_round_trip": bool(
            hard.get("same_day_round_trip")
            or constraints.get("same_day_round_trip")
            or sub.get("same_day_round_trip")
        ),
        "business_start": hard.get("business_start") or constraints.get("business_start") or sub.get("business_start"),
        "business_end": hard.get("business_end") or constraints.get("business_end") or sub.get("business_end"),
        "buffer_hours": hard.get("buffer_hours") or constraints.get("buffer_hours") or sub.get("buffer_hours"),
        "transport_mode": hard.get("transport_mode") or constraints.get("transport_mode") or sub.get("transport_mode"),
        "user_transport_min": (
            hard.get("user_transport_min")
            or constraints.get("user_transport_min")
            or sub.get("user_transport_min")
        ),
        "redundancy_min": (
            hard.get("redundancy_min")
            or constraints.get("redundancy_min")
            or sub.get("redundancy_min")
        ),
        "time_source": hard.get("time_source") or constraints.get("time_source") or sub.get("time_source"),
        "airline_policy": sub.get("airline_policy", "any"),
        "lcc_policy": sub.get("lcc_policy", "any"),
        "exclude_airlines": sub.get("exclude_airlines", []),
        "max_extra_duration_hours": sub.get("max_extra_duration_hours"),
        "max_total_duration_hours": sub.get("max_total_duration_hours"),
        "origin_airport_preference": sub.get("origin_airport_preference", "all"),
        **_custom_time_preferences(sub),
    }


def _merge_source_stats(target: dict, incoming: dict) -> None:
    for key, value in (incoming or {}).items():
        if key in {"total_raw", "after_dedup", "after_dedup_by_cabin", "enriched_count"}:
            target[key] = target.get(key, 0) + (value or 0) if isinstance(value, int) else value
            continue
        if not isinstance(value, dict):
            target[key] = value
            continue
        current = target.setdefault(
            key,
            {"count": 0, "cabin_counts": {}, "status": value.get("status", "")},
        )
        current["count"] = current.get("count", 0) + int(value.get("count") or 0)
        current["status"] = (
            "成功" if "成功" in str(value.get("status", "")) else current.get("status", value.get("status", ""))
        )
        for cabin, count in (value.get("cabin_counts") or {}).items():
            current.setdefault("cabin_counts", {})
            current["cabin_counts"][cabin] = current["cabin_counts"].get(cabin, 0) + int(count or 0)


def _source_error_key(item):
    return tuple(item.get(k) for k in ("leg", "origin_airport", "dest_airport", "depart_date",
                                       "source", "cabin_class", "error"))


def _merge_source_errors(target: list[dict], incoming, **context) -> None:
    seen = {
        _source_error_key(item)
        for item in target
        if isinstance(item, dict)
    }
    for item in incoming or []:
        if not isinstance(item, dict):
            continue
        item = {**item, **context}
        key = _source_error_key(item)
        if key in seen:
            continue
        seen.add(key)
        target.append(item)


def _dedupe_flights(flights: list[dict]) -> list[dict]:
    """有行程身份时按起降机场保留最低价；身份不足的有效报价各自保留。"""
    kept = []
    slots = {}
    for flight in flights or ():
        if not isinstance(flight, dict):
            continue
        price = flight.get("price")
        if isinstance(price, bool) or not _valid_price(price):
            continue
        identity = flight_itinerary_identity_key(flight)
        if identity is not None:
            key = (*identity, _flight_airport_value(flight, "departure"), _flight_airport_value(flight, "arrival"))
            if key in slots:
                index = slots[key]
                if float(flight["price"]) < float(kept[index]["price"]):
                    kept[index] = flight
                continue
            slots[key] = len(kept)
        kept.append(flight)
    return sorted(kept, key=lambda item: float(item["price"]))



def _aggregator_collect(aggregator, origin, destination, date_str, passengers=None, **kwargs):
    try:
        params = inspect.signature(aggregator.collect).parameters
    except (TypeError, ValueError):
        params = {}
    if "passengers" in params:
        kwargs["passengers"] = passengers
    if "request_reason" not in params:
        kwargs.pop("request_reason", None)
    if "panel_only" not in params:
        kwargs.pop("panel_only", None)
    return aggregator.collect(origin, destination, date_str, **kwargs)

def _leg_airport_coverage(aggregator, data, direction):
    value = (data or {}).get("airport_coverage") or getattr(aggregator, "last_airport_coverage", {})
    return {**value, "direction": direction} if isinstance(value, dict) and value else {}


def _is_empty_fetch_unit(unit):
    return (
        unit.get("source_status") == "empty"
        and unit.get("raw_schema_valid") is True
        and all(type(unit.get(key)) is int and unit[key] == 0 for key in (
            "raw_result_count", "raw_flight_count", "valid_flight_count",
        ))
        and unit.get("is_enrichment") is not True
        and unit.get("role") != "enrichment"
    )


def _classify_leg_collection_outcome(data, *, panel_only=False):
    if not isinstance(data, dict):
        return "panel_uncollected" if panel_only else "collection_failed"
    flights = data.get("flights")
    if isinstance(flights, list) and any(isinstance(f, dict) and _valid_price(f.get("price")) for f in flights):
        return "quoted"
    coverage = data.get("airport_coverage") or {}
    scope = data.get("query_scope") or {}
    if not isinstance(coverage, dict) or not isinstance(scope, dict):
        return "collection_failed"
    records = coverage.get("pair_records") or []
    if not isinstance(records, list):
        return "collection_failed"
    states = {row.get("state") for row in records if isinstance(row, dict)}
    units = [
        row for row in data.get("fetch_evidence_units") or []
        if isinstance(row, dict) and not row.get("is_enrichment") and row.get("role") != "enrichment"
    ]
    if states == {"panel_uncollected"} or (panel_only and not states and not units):
        return "panel_uncollected"
    if states == {"data_unusable"}:
        return "data_unusable"
    if coverage.get("complete") is False or (coverage.get("uncovered_pair_count") or 0) > 0:
        return "incomplete_coverage"
    if any(
        row.get("source_status") in {"success", "cache", "empty"} and (
            row.get("raw_schema_valid") is False or (
                not row.get("valid_flight_count")
                and any(row.get(key) not in (None, 0) for key in ("raw_result_count", "raw_flight_count"))
            )
        ) for row in units
    ):
        return "data_unusable"
    if flights == [] and _valid_price(data.get("pre_filter_flight_count")):
        return "filtered_empty"
    if flights != [] or type(data.get("pre_filter_flight_count")) is not int or data["pre_filter_flight_count"] != 0:
        return "collection_failed"
    if coverage.get("complete") is not True or coverage.get("uncovered_pair_count") != 0 or not records:
        return "collection_failed"

    def pair_set(value):
        if not isinstance(value, list) or any(
            not isinstance(pair, (list, tuple)) or len(pair) != 2
            or not all(isinstance(code, str) and code for code in pair) for pair in value
        ):
            return set()
        return {tuple(pair) for pair in value}

    planned = pair_set(scope.get("planned_pairs"))
    date_str = scope.get("depart_date")
    required = scope.get("required_sources_by_cabin")
    if (not planned or not date_str or coverage.get("depart_date") != date_str
            or pair_set(coverage.get("planned_pairs")) != planned
            or pair_set(coverage.get("covered_pairs")) != planned
            or len(planned) != len(records) or coverage.get("planned_pair_count") != len(planned)
            or coverage.get("covered_pair_count") != len(planned)
            or not isinstance(required, dict) or not required
            or any(not isinstance(names, list) or not names for names in required.values())):
        return "collection_failed"
    seen_pairs = set()
    for pair in records:
        if not isinstance(pair, dict):
            return "collection_failed"
        key = (pair.get("origin"), pair.get("destination"))
        cabins = pair.get("cabins") or {}
        if (not isinstance(cabins, dict) or not all(isinstance(code, str) for code in key)
                or key not in planned or key in seen_pairs or pair.get("covered") is not True
                or pair.get("state") != "covered_empty"
                or any(not isinstance(cabins.get(cabin), dict) or cabins[cabin].get("state") != "covered_empty"
                       for cabin in required)):
            return "collection_failed"
        seen_pairs.add(key)
        for cabin, names in required.items():
            for source in names:
                matches = [
                    row for row in units
                    if (row.get("origin_airport"), row.get("dest_airport")) == key
                    and row.get("depart_date") == date_str and row.get("cabin_class") == cabin
                    and row.get("source") == source
                ]
                if not matches or not all(_is_empty_fetch_unit(row) for row in matches):
                    return "collection_failed"
                if any(isinstance(err, dict)
                       and err.get("source") in (None, "collection", source)
                       and err.get("cabin_class") in (None, "", cabin)
                       and err.get("origin_airport") in (None, "", key[0])
                       and err.get("dest_airport") in (None, "", key[1])
                       and err.get("depart_date") in (None, "", date_str)
                       for err in data.get("source_errors") or []):
                    return "collection_failed"
    return "covered_empty"


def _airport_pair_coverage(origin, destination, cabins, required, units, data, errors, panel_only):
    by_cabin = {}
    for cabin in cabins:
        expected = required.get(cabin)
        rows = [u for u in units if isinstance(u, dict) and u.get("cabin_class", "economy") == cabin
                and not u.get("is_enrichment") and u.get("role") != "enrichment"
                and (expected is None or str(u.get("source", "")).lower() in expected)]
        quoted = [u for u in rows if _valid_price(u.get("valid_flight_count"))]
        if quoted:
            fresh = any(u.get("collection_state") not in {"panel_reused", "cache", "cache_reused"}
                        for u in quoted)
            state, reason = ("covered_quoted" if fresh else "covered_reused"), ""
        elif expected == []:
            state, reason = "uncovered_skipped", "未配置适用报价源"
        elif rows:
            unresolved = expected is not None and set(expected) - {str(u.get("source", "")).lower() for u in rows}
            bad = any(u.get("raw_schema_valid") is False or
                      (u.get("raw_result_count") not in (None, 0) and not u.get("valid_flight_count")) or
                      (u.get("raw_flight_count") not in (None, 0) and not u.get("valid_flight_count"))
                      for u in rows if u.get("source_status") in {"empty", "success", "cache"})
            empty = all(_is_empty_fetch_unit(u) for u in rows)
            if bad:
                state, reason = "data_unusable", "原始记录或结构不可用"
            elif empty and expected and not unresolved and not any(
                    e.get("source") in (None, "collection", *expected) and e.get("cabin_class") in (None, "", cabin)
                    for e in errors):
                state, reason = "covered_empty", ""
            else:
                statuses = {str(u.get("source_status") or "") for u in rows}
                failed = any(status in {"failed", "failure", "error", "exception", "timeout"} for status in statuses)
                skipped = any(status.startswith(("skipped", "not_configured")) and status != "skipped_panel_only"
                              for status in statuses)
                missing = panel_only and (unresolved or "skipped_panel_only" in statuses
                                          or any(u.get("collection_state") == "panel_missing" for u in rows))
                state = ("uncovered_failed" if failed or errors else "uncovered_skipped" if skipped
                         else "panel_uncollected" if missing else "uncovered_failed")
                reason = "; ".join(str(u.get("skipped_reason") or u.get("reason") or u.get("error")
                                       or u.get("source_status") or "报价证据缺失") for u in rows)
                if unresolved:
                    reason += "; 适用报价源证据缺失"
        elif expected is None and any(_valid_price(f.get("price")) and
                                      (f.get("cabin_class") or "economy") == cabin
                                      for f in (data or {}).get("flights", [])):
            state, reason = "covered_quoted", ""
        elif panel_only and not errors:
            state, reason = "panel_uncollected", "未取得该范围的有效证据（今日未采，未发起补采）"
        else:
            state = "uncovered_failed"
            reason = "; ".join(str(e.get("error") or "请求未完成") for e in errors) or "未取得报价源证据"
        by_cabin[cabin] = {"state": state, "reason": reason, "sources": rows,
                           "collected_at": min((str(u["collected_at"]) for u in rows if u.get("collected_at")), default=None)}
    covered = all(v["state"] in {"covered_quoted", "covered_reused", "covered_empty"} for v in by_cabin.values())
    states = [v["state"] for v in by_cabin.values()]
    state = next((s for s in states if s not in {"covered_quoted", "covered_reused", "covered_empty"}),
                 "covered_quoted" if "covered_quoted" in states else
                 "covered_reused" if "covered_reused" in states else "covered_empty")
    return {"origin": origin, "destination": destination, "state": state, "covered": covered,
            "cabins": by_cabin, "reason": "; ".join(v["reason"] for v in by_cabin.values() if v["reason"])}


def collect_for_airport_matrix(
    aggregator: FlightAggregator,
    origins: list[str],
    destinations: list[str],
    date_str: str,
    cabin_classes=None,
    route_type: str | None = None,
    passengers=None,
    request_reason: str | None = None,
    *,
    panel_only: bool | None = None,
    direction: str = "outbound",
) -> dict | None:
    origins = list(dict.fromkeys(_clean_airport_codes(origins)))
    destinations = list(dict.fromkeys(_clean_airport_codes(destinations)))
    if not origins or not destinations:
        return None
    cabins = cabin_classes if isinstance(cabin_classes, (list, tuple)) else [cabin_classes or "economy"]
    cabins = list(dict.fromkeys(c or "economy" for c in cabins))
    sources = getattr(aggregator, "search_sources", None)
    required = {c: None if sources is None else [
        str(getattr(s, "name", type(s).__name__)).lower() for s in sources
        if getattr(s, "role", "") not in {"enrichment", "reference"} and source_supports_cabin(s, c)
    ] for c in cabins}
    combinations = _airport_matrix_pairs(origins, destinations)
    coverage = dict(direction=direction, depart_date=date_str, cabins=cabins,
                    planned_pairs=[list(p) for p in combinations], planned_pair_count=len(combinations),
                    covered_pairs=[], uncovered_pairs=[], pair_records=[], complete=False)
    merged = dict(flights=[], price_insights={}, dual_source_price_anomalies=[], fetch_evidence_units=[],
                  attempted_airport_pairs=[], source_stats={}, source_errors=[], raw_by_source={},
                  sources_used="", source="", collected_at=None,
                  collection_freshness=[])
    sources_used, single_data = [], None
    for index, (origin, destination) in enumerate(combinations):
        if index:
            safe_log(f"[机场组合决策] 主组合={origins[0]}->{destinations[0]} "
                     f"有效方案数={len(_dedupe_flights(merged['flights']))} "
                     f"决策=继续搜{origin}->{destination}（完整机场矩阵）")
        print(f"[城市搜索] 采集 {origin}→{destination} {date_str}")
        kwargs = {"cabin_classes": cabin_classes}
        if route_type:
            kwargs["route_type"] = route_type
        if panel_only is not None:
            kwargs["panel_only"] = panel_only
        reason = request_reason if index == 0 else (
            "机场组合回退" if request_reason is None else f"{request_reason}/机场组合回退"
        )
        try:
            data = _aggregator_collect(aggregator, origin, destination, date_str,
                                       passengers=passengers, request_reason=reason, **kwargs)
            scope = getattr(aggregator, "last_call_scope", None)
            scope_ok = scope is None or isinstance(scope, dict) and (
                scope.get("origin"), scope.get("destination"), scope.get("depart_date")
            ) == (origin, destination, date_str)
            if not scope_ok:
                raise ValueError("机场组合采集快照范围不匹配")
            snapshot = getattr(aggregator, "last_call_snapshot", None)
            if isinstance(snapshot, dict) and snapshot.get("call_scope") != scope:
                raise ValueError("机场组合采集快照调用不匹配")
            data = copy.deepcopy(data) if data else None
            evidence = data or (copy.deepcopy(snapshot) if isinstance(snapshot, dict) else {
                field: copy.deepcopy(getattr(aggregator, f"last_{field}", default))
                for field, default in (
                    ("fetch_evidence_units", []), ("source_errors", []), ("source_stats", {}),
                    ("collection_freshness", []), ("raw_by_source", {}), ("price_insights", {}),
                    ("collected_at", None),
                )
            })
            if isinstance(snapshot, dict) and isinstance(snapshot.get("fetch_evidence_units"), list):
                units = copy.deepcopy(snapshot["fetch_evidence_units"])
            else:
                units = evidence.get("fetch_evidence_units", [])
            errors = evidence.get("source_errors") or []
        except Exception as exc:
            data, units, evidence = None, [], {}
            errors = [{"source": "collection", "error": _redact_api_key(str(exc))}]
        units = units if isinstance(units, list) else []
        record = _airport_pair_coverage(origin, destination, cabins, required, units, data, errors, panel_only)
        coverage["pair_records"].append(record)
        coverage["covered_pairs" if record["covered"] else "uncovered_pairs"].append([origin, destination])
        merged["attempted_airport_pairs"].append([origin, destination])
        merged["fetch_evidence_units"].extend(units)
        _merge_source_errors(merged["source_errors"], errors, leg=direction, origin_airport=origin,
                             dest_airport=destination, depart_date=date_str)
        if data:
            single_data = data
        for flight in (data or {}).get("flights", []):
            flight["search_origin"] = flight.get("search_origin") or origin
            flight["search_destination"] = flight.get("search_destination") or destination
        merged["flights"].extend((data or {}).get("flights", []))
        if not merged["price_insights"] and evidence.get("price_insights"):
            merged["price_insights"] = evidence["price_insights"]
        _merge_source_stats(merged["source_stats"], evidence.get("source_stats", {}))
        merged["dual_source_price_anomalies"].extend(evidence.get("dual_source_price_anomalies", []) or [])
        merged["raw_by_source"].update(evidence.get("raw_by_source") or {})
        merged["collection_freshness"].extend(evidence.get("collection_freshness") or [])
        if evidence.get("collected_at"):
            merged["collected_at"] = min(value for value in (
                merged["collected_at"], evidence["collected_at"]
            ) if value)
        for name in str(evidence.get("sources_used") or evidence.get("source") or "").split("+"):
            if name and name not in sources_used:
                sources_used.append(name)
    coverage.update(covered_pair_count=len(coverage["covered_pairs"]),
                    uncovered_pair_count=len(coverage["uncovered_pairs"]),
                    complete=not coverage["uncovered_pairs"])
    aggregator.last_airport_coverage = coverage
    aggregator.last_source_errors = list(merged["source_errors"])
    if len(combinations) == 1 and single_data:
        result = _filter_data_to_airports(single_data, origins, destinations)
        result["attempted_airport_pairs"] = merged["attempted_airport_pairs"]
    else:
        result = _filter_data_to_airports(merged, origins, destinations)
        result["flights"] = _dedupe_flights(result["flights"])
        result["total_count"] = len(result["flights"])
        result["source_stats"]["after_dedup"] = len(result["flights"])
        result["sources_used"] = "+".join(sources_used)
        result["source"] = result["sources_used"]
    pre_filter = sum(1 for flight in merged["flights"] if _valid_price(flight.get("price")))
    retained = [flight["price"] for flight in result["flights"] if _valid_price(flight.get("price"))]
    result.update(
        airport_coverage=coverage,
        query_scope=dict(direction=direction, depart_date=date_str, origins=origins, destinations=destinations,
                         planned_pairs=coverage["planned_pairs"], required_sources_by_cabin=required),
        fetch_evidence_units=merged["fetch_evidence_units"],
        source_errors=merged["source_errors"],
        pre_filter_flight_count=pre_filter,
        airport_filtered_flights=max(0, pre_filter - sum(
            _valid_price(flight.get("price")) for flight in
            _filter_data_to_airports({"flights": merged["flights"]}, origins, destinations)["flights"]
        )),
        count=len(result["flights"]),
        min_price=min(retained, key=float) if retained else None,
    )
    outcome = _classify_leg_collection_outcome(result, panel_only=panel_only)
    result["collection_outcome"] = outcome
    result["empty_reason"] = "" if outcome == "quoted" else outcome
    if outcome == "covered_empty" or coverage.get("planned_pair_count", 0) > 1 or coverage.get("complete") is False:
        result.setdefault("source_stats", {})["_airport_coverage"] = {direction: coverage}
    return result


def collect_nearby_dates(
    aggregator: FlightAggregator,
    sub: dict,
    cabin_classes=None,
    target_min_price=None,
    fresh_scope: str = "all",
    *,
    force_panel_only: bool = False,
) -> list[dict]:
    try:
        days_range = int(sub.get("date_flexibility") or 0)
    except (TypeError, ValueError):
        days_range = 0
    if days_range <= 0:
        return []

    center = date.fromisoformat(sub["depart_date"])
    results = [
        {
            "date": sub["depart_date"],
            "offset": 0,
            "min_price": target_min_price,
            "count": None,
            "selected": True,
        }
    ]
    searched_offsets = {0}
    calendar_sources = list(aggregator.search_sources)
    route_type = _subscription_route_type(
        sub,
        _subscription_airports(sub, "origin_airports_active", "origin_airports", "origin"),
        _subscription_airports(sub, "destination_airports_active", "destination_airports", "destination"),
    )

    panel_only_evaluation = (
        force_panel_only or str(fresh_scope or "").strip().lower() == "primary_only"
    )
    primary_aggregator = FlightAggregator(calendar_sources, [], route_type=route_type)

    for stage in [1, 3, 7]:
        if days_range < stage:
            continue
        stage_results = []
        for offset in range(-stage, stage + 1):
            if offset == 0 or offset in searched_offsets:
                continue
            searched_offsets.add(offset)
            check_date = center + timedelta(days=offset)
            date_str = check_date.isoformat()
            try:
                data = collect_for_airport_matrix(
                    primary_aggregator,
                    _subscription_airports(
                        sub, "origin_airports_active", "origin_airports", "origin"
                    ),
                    _subscription_airports(
                        sub, "destination_airports_active", "destination_airports", "destination"
                    ),
                    date_str,
                    cabin_classes=cabin_classes,
                    route_type=route_type,
                    passengers=_subscription_passengers(sub),
                    request_reason="弹性日期",
                    panel_only=True if panel_only_evaluation else False,
                )
                flights = data.get("flights", []) if data else []
                prices = [
                    flight.get("price")
                    for flight in flights
                    if _valid_price(flight.get("price"))
                ]
                freshness_rows = [
                    item
                    for item in ((data or {}).get("collection_freshness") or [])
                    if isinstance(item, dict)
                    and item.get("state") not in {"panel_missing", "skipped"}
                ]
                contributed_sources = sorted(
                    {
                        str(source).lower()
                        for flight in flights
                        for source in str(
                            flight.get("data_source") or flight.get("source") or ""
                        ).split("+")
                        if source
                    }
                )
                collected_values = [
                    str(item.get("collected_at"))
                    for item in freshness_rows
                    if item.get("collected_at")
                ]
                reused = any(
                    item.get("state") == "panel_reused" for item in freshness_rows
                )
                outcome = _classify_leg_collection_outcome(data, panel_only=panel_only_evaluation)
                state, note = {
                    "quoted": ("panel_reused" if reused else "fresh", ""),
                    "covered_empty": ("covered_empty", "已查询，未返回报价"),
                    "filtered_empty": ("filtered_empty", "当前启用机场无报价"),
                    "data_unusable": ("data_unusable", "数据不可用"),
                    "incomplete_coverage": ("incomplete_coverage", "覆盖不完整"),
                    "panel_uncollected": ("panel_missing", "今日未采"),
                    "collection_failed": ("collection_failed", "采集失败"),
                }[outcome]
                stage_results.append(
                    {
                        "date": date_str,
                        "offset": offset,
                        "min_price": min(prices) if prices else None,
                        "count": len(flights),
                        "selected": False,
                        "sources": contributed_sources,
                        "collected_at": min(collected_values) if collected_values else (data or {}).get("collected_at"),
                        "collection_state": state,
                        "airport_coverage": _leg_airport_coverage(primary_aggregator, data, "outbound"),
                        "today_uncollected": state == "panel_missing",
                        "note": note,
                    }
                )
            except Exception as exc:
                logging.error(f"{date_str} 相邻日期采集失败: {exc}")
                stage_results.append(
                    {
                        "date": date_str,
                        "offset": offset,
                        "min_price": None,
                        "count": 0,
                        "selected": False,
                        "sources": [],
                        "collected_at": None,
                        "collection_state": "collection_failed",
                        "today_uncollected": False,
                        "note": "采集失败",
                    }
                )
        results.extend(stage_results)
        if target_min_price is None and not panel_only_evaluation:
            break
        if not panel_only_evaluation and not any(
            item.get("min_price") is not None and item["min_price"] < target_min_price
            for item in stage_results
        ):
            break
    return results


def _sources_for_price(flights: list[dict], price) -> list[str]:
    """返回恰好贡献指定入池价的源集合。"""
    try:
        expected = float(price)
    except (TypeError, ValueError):
        return []
    sources = set()
    for flight in flights or []:
        try:
            current = float(flight.get("price"))
        except (TypeError, ValueError):
            continue
        if current != expected:
            continue
        source_value = (
            flight.get("price_source")
            or flight.get("data_source")
            or flight.get("source")
        )
        for source in str(source_value or "").replace("|", "+").split("+"):
            source = source.strip().lower()
            if source:
                sources.add(source)
    return sorted(sources)


def _departure_reference_now() -> datetime:
    """计划起飞时刻核验的参考时刻：上海时区的当前时刻（带时区）。"""
    return datetime.now(SHANGHAI_TZ)


def _constraint_history_flights(analysis: dict | None) -> list[dict]:
    """仅返回当前硬约束过滤后可用于同条件价格历史的候选。"""
    return [
        flight
        for flight in ((analysis or {}).get("all_flights") or [])
        if isinstance(flight, dict) and _valid_price(flight.get("price"))
    ]


def _merge_constraint_history_trend(
    previous_risk: dict | None,
    constraint_risk: dict | None,
) -> dict:
    """只替换历史趋势字段，不改变既有购买/等待风险判定。"""
    result = dict(previous_risk or {})
    if isinstance(constraint_risk, dict) and "trend" in constraint_risk:
        result["trend"] = constraint_risk["trend"]
    return result


def _notification_tcurve(route_info: dict) -> dict:
    """只读生成邮件曲线；统计失败不得中断订阅交付。"""
    try:
        _round_id, db_path = get_current_round()
        return build_notification_tcurve(route_info, db_path=db_path)
    except Exception as exc:
        safe_log(f"[T曲线] 读取失败 跳过渲染 原因={type(exc).__name__}:{exc}")
        return {}


def _notification_forecast(route_info: dict) -> dict:
    """只读计算预测闸门；未通过时不向通知 payload 写空结构。"""
    try:
        _round_id, db_path = get_current_round()
        result = build_notification_forecast(route_info, db_path=db_path)
        if not result.get("eligible"):
            safe_log(f"[预测] {result.get('reason')} 跳过渲染")
        return result
    except Exception as exc:
        safe_log(f"[预测] 读取失败 跳过渲染 原因={type(exc).__name__}:{exc}")
        return {"eligible": False, "reason": "读取失败"}


def _notification_provenance_context(route_info: dict) -> dict:
    """只读加载本次通知所需的统计依据；失败时保留原通知交付。"""
    try:
        _round_id, db_path = get_current_round()
        return build_route_provenance_context_from_info(route_info, db_path=db_path)
    except Exception as exc:
        safe_log(f"[依据] 读取失败 跳过附着 原因={type(exc).__name__}:{exc}")
        return {}


def _safe_system_health_check(
    *,
    source_stats,
    flights,
    analysis_result,
    route_type,
    cabin_class: str,
    run_collected_at,
) -> dict:
    """只读执行系统健康检查；遥测异常不得中断订阅通知交付。"""
    try:
        observed_day = canonicalize_observed_at(
            run_collected_at or None
        ).observed_day_shanghai
        result = system_health_check(
            source_stats=source_stats,
            flights=flights,
            analysis_result=analysis_result,
            route_type=route_type,
            cabin_class=cabin_class,
            observed_day=observed_day,
        )
        return result if isinstance(result, dict) else {}
    except Exception as exc:
        safe_log(
            f"[健康检查] 执行失败 跳过附着 原因={type(exc).__name__}:{redact_text(str(exc))}"
        )
        return {}


def _append_analysis_log_safely(analysis: dict) -> bool:
    """追加分析遥测日志；兼容非JSON原生类型，IO/序列化失败不得中断订阅通知交付。"""
    try:
        log_entry = {**analysis, "logged_at": datetime.now().isoformat()}
        serialized = json.dumps(log_entry, ensure_ascii=False, default=str)
        with ANALYSIS_LOG.open("a", encoding="utf-8") as file:
            file.write(serialized + "\n")
        return True
    except Exception as exc:
        safe_log(
            f"[分析日志] 写入失败 跳过落盘 原因={type(exc).__name__}:{redact_text(str(exc))}"
        )
        return False


def _report_collection_startup(startup_callback, payload: dict) -> None:
    """Best-effort startup signal; diagnostics must not break collection."""
    if startup_callback is None:
        return
    try:
        startup_callback(dict(payload))
    except Exception as exc:
        safe_log(
            f"[采集启动握手] 回报失败 status={payload.get('status')} "
            f"原因={type(exc).__name__}:{exc}"
        )


def process_subscription(
    sub: dict,
    ensure_db: bool = True,
    preflight_result: dict | None = None,
    web_trigger: bool = False,
    manage_collection_round: bool = True,
    collection_round_id: str | None = None,
    startup_callback=None,
) -> bool | dict:
    """Hold the process-wide collection gate around a top-level subscription."""
    if not manage_collection_round:
        _report_collection_startup(
            startup_callback,
            {
                "status": "started",
                "holder_round_id": collection_round_id,
                "entrypoint": "single_subscription",
            },
        )
        return _process_subscription_locked(
            sub,
            ensure_db=ensure_db,
            preflight_result=preflight_result,
            web_trigger=web_trigger,
            manage_collection_round=False,
            collection_round_id=collection_round_id,
        )

    preflight = preflight_result or evaluate_subscription_preflight(
        sub,
        today=_shanghai_today(),
    )
    if preflight.get("skip"):
        _log_preflight_skip(sub, preflight)
        safe_log(
            "[\u8ba2\u9605\u524d\u7f6e\u6821\u9a8c] "
            "\u672c\u8f6e\u68c0\u67e5=1 \u8df3\u8fc7=1"
        )
        _report_collection_startup(
            startup_callback,
            {
                "status": "startup_error",
                "holder_round_id": None,
                "entrypoint": "single_subscription",
            },
        )
        return True

    round_id = collection_round_id or _make_round_id(sub)
    try:
        singleflight = acquire_collection_singleflight(round_id)
    except Exception:
        _report_collection_startup(
            startup_callback,
            {
                "status": "startup_error",
                "holder_round_id": None,
                "entrypoint": "single_subscription",
            },
        )
        raise
    if not singleflight.acquired:
        busy_status = collection_busy_status(
            singleflight,
            entrypoint="single_subscription",
        )
        _report_collection_startup(startup_callback, busy_status)
        return busy_status
    _report_collection_startup(
        startup_callback,
        {
            "status": "started",
            "holder_round_id": round_id,
            "entrypoint": "single_subscription",
        },
    )
    try:
        return _process_subscription_locked(
            sub,
            ensure_db=ensure_db,
            preflight_result=preflight,
            web_trigger=web_trigger,
            manage_collection_round=True,
            collection_round_id=round_id,
        )
    finally:
        singleflight.release()


def _return_phase_context(sub: dict, today: date) -> dict | None:
    hard = sub.get("hard_constraints") or {}
    constraints = sub.get("constraints") or {}
    if (
        not _as_bool(sub.get("round_trip", hard.get("round_trip", False)))
        or any(_as_bool(item.get("same_day_round_trip", False)) for item in (sub, hard, constraints))
        or sub.get("date_flexibility", 0) not in (0, "0", None)
    ):
        return None
    try:
        outbound = date.fromisoformat(sub["depart_date"])
        returning = date.fromisoformat(sub.get("return_date") or hard.get("return_date"))
    except (KeyError, TypeError, ValueError):
        return None
    if not outbound < today <= returning:
        return None
    return {
        "processing_phase": "return_only",
        "original_outbound_date": outbound.isoformat(),
        "phase_label": f"返程(原去程计划出发日 {outbound:%m-%d} 已过)",
        "origin": sub["destination"], "destination": sub["origin"],
        "depart_date": returning.isoformat(), "return_date": None,
        "round_trip": False,
    }


def _return_phase_preferences(sub: dict, context: dict) -> dict:
    import copy

    view = copy.deepcopy(sub)
    # The original subscription remains the identity/fingerprint authority.
    containers = ("hard_constraints", "constraints", "soft_preferences", "preferences", "basic", "advanced_rules")
    pending = [view]
    amounts = {"budget", "max_budget", "max_price", "target_price", "ideal_price", "target_price_effective"}
    while pending:
        item = pending.pop()
        for key in amounts:
            item.pop(key, None)
        for key in ("budget_mode", "max_budget_mode", "target_price_mode"):
            item[key] = "none"
        item["budget_strategy"] = "explicit"
        pending.extend(item[key] for key in containers if isinstance(item.get(key), dict))
    view.update(context)
    view.update({
        "origin_city": sub.get("destination_city"), "destination_city": sub.get("origin_city"),
        "origin_type": sub.get("destination_type"), "destination_type": sub.get("origin_type"),
        "origin_airports": sub.get("destination_airports"),
        "destination_airports": sub.get("origin_airports"),
        "origin_airports_active": _subscription_airports(sub, "destination_airports_active", "destination_airports", "destination"),
        "destination_airports_active": _subscription_airports(sub, "origin_airports_active", "origin_airports", "origin"),
        "date_flexibility": sub.get("return_date_flexibility", 0),
    })
    preferences = subscription_preferences(view)
    constraints = copy.deepcopy(view.get("hard_constraints") or {})
    constraints.update(_custom_time_preferences(view, hard_first=True))
    for item in (preferences, constraints):
        item.update({
            "direction": "return", "round_trip": False,
            "departure_slots": sub.get("return_departure_slots"),
            "arrival_slots": sub.get("return_arrival_slots"),
            "preferred_departure_slots": sub.get("return_departure_slots"),
            "preferred_arrival_slots": sub.get("return_arrival_slots"),
            "target_price_mode": "none", "budget_mode": "none", "max_budget_mode": "none",
            "budget_strategy": "explicit",
        })
    view["hard_constraints"] = constraints
    return {"preferences": preferences, "constraints": constraints, "view": view}


def _process_return_phase(sub, context, agg, constraint_fp, route_type, request_passengers,
                          collection_options, web_trigger=False) -> bool:
    import copy

    projected = _return_phase_preferences(sub, context)
    view = projected["view"]
    origins, destinations = view["origin_airports_active"], view["destination_airports_active"]
    depart_date = context["depart_date"]
    route = f"{context['origin']}-{context['destination']}"
    data = collect_for_airport_matrix(
        agg, origins, destinations, depart_date,
        cabin_classes=sub.get("cabin_classes"), route_type=route_type, passengers=request_passengers,
        direction="return",
    )
    source_errors = _source_error_items(agg, data)
    return_coverage = _leg_airport_coverage(agg, data, "return")
    data = copy.deepcopy(data or {})
    if return_coverage.get("planned_pair_count", 0) > 1 or return_coverage.get("complete") is False:
        data.setdefault("source_stats", {})["_airport_coverage"] = {"return": return_coverage}
    collected_at = data.get("collected_at") or None
    normalized = [
        _normalize_detail_flight(item, item.get("data_source") or item.get("source"))
        for item in data.get("flights", [])
    ]
    for item in normalized:
        item["collected_at"] = item.get("collected_at") or collected_at
    flights = [item for item in _filter_data_to_airports({"flights": normalized}, origins, destinations).get("flights", [])
               if _valid_price(item.get("price"))]
    outcome = _classify_leg_collection_outcome({**data, "flights": flights})
    empty_continuation_readonly = outcome in {"covered_empty", "filtered_empty"}
    if not flights and not empty_continuation_readonly:
        reason = "返程采集未返回有效航班"
        safe_log(f"[返程采集失败] 日期={depart_date} 原因={reason}")
        _log_subscription_failure(sub, source_errors=source_errors, reason=reason)
        if web_trigger:
            _notify_subscription_failure(sub, source_errors=source_errors, reason=reason)
        return False
    data["flights"], data["total_count"] = flights, len(flights)
    previous_prices = get_previous_snapshot_prices(route, depart_date, constraint_fingerprint=constraint_fp)
    for item in flights:
        if flight_itinerary_identity_key(item) is not None and item.get("flight_combo") in previous_prices:
            item["previous_price"] = previous_prices[item["flight_combo"]]
    save_raw_response(route, depart_date, data)
    analysis = analyze_all_flights(
        flights, data.get("price_insights"), mode=sub.get("mode", "balanced"), priorities=sub.get("priorities"),
        user_preferences=projected["preferences"], hard_constraints=projected["constraints"],
        departure_reference_now=_departure_reference_now(),
        low_price_trip_type="return_only",
    )
    if not empty_continuation_readonly and return_coverage.get("complete", True):
        save_flight_details(route, depart_date, _constraint_history_flights(analysis), constraint_fingerprint=constraint_fp)
    identity = _subscription_identifier(sub, route)
    since = get_constraint_epoch_boundary(route, depart_date, None, constraint_fp, subscription_id=identity)
    limit = get_constraint_history_limit(route, depart_date, None, constraint_fp, subscription_id=identity, default_limit=14)
    history = get_lowest_price_history(route, depart_date, limit=limit, constraint_fingerprint=constraint_fp,
                                       include_metadata=True, since=since)
    days = (date.fromisoformat(depart_date) - _shanghai_today()).days
    current = (analysis.get("price_range") or [None])[0]
    nearby = collect_nearby_dates(agg, view, cabin_classes=_reference_cabin_classes(sub), target_min_price=current,
                                  fresh_scope="primary_only" if empty_continuation_readonly else collection_options.get("fresh_scope", "primary_only"),
                                  **({"force_panel_only": True} if empty_continuation_readonly else {}))
    analysis.update({
        **context, "days_to_dept": days, "collected_at": collected_at,
        "hard_constraints": projected["constraints"], "soft_preferences": view.get("soft_preferences", {}),
        "notification_goals": sub.get("notification_goals", {}),
        "source_stats": data.get("source_stats", {}), "source_errors": source_errors,
        "collection_failures": [], "collection_freshness": data.get("collection_freshness", []),
        "constraint_fingerprint": constraint_fp, "constraint_price_history": history,
        "nearby_dates": nearby, "dual_source_price_anomalies": data.get("dual_source_price_anomalies", []),
    })
    if empty_continuation_readonly:
        _attach_empty_leg_metadata(analysis, data, outcome)
    route_info = {
        **view, **context, "route_type": route_type,
        "constraint_fingerprint": constraint_fp, "lowest_price_history": history,
        "previous_prices": previous_prices, "source_stats": data.get("source_stats", {}),
        "source_errors": source_errors, "collected_at": collected_at, "nearby_dates": nearby,
        "data_freshness": {"legs": [{**item, "direction": "返程"} for item in data.get("collection_freshness", [])
                                      if isinstance(item, dict)]},
    }
    route_info["tcurve"] = _notification_tcurve(route_info)
    forecast = _notification_forecast(route_info)
    if forecast.get("eligible"):
        route_info["forecast"] = forecast
    route_info["provenance_context"] = _notification_provenance_context(route_info)
    delivered = _deliver_notification(sub, route, {
        "analysis_result": analysis, "route_info": route_info,
        "source_stats": data.get("source_stats"), "price_insights": data.get("price_insights"),
    })
    if not delivered:
        _log_subscription_failure(sub, reason="返程通知未发送成功")
    return delivered


def _attach_empty_leg_metadata(analysis, data, outcome):
    analysis.update(
        collection_outcome=outcome,
        airport_coverage=(data or {}).get("airport_coverage") or {},
        empty_reason=(data or {}).get("empty_reason") or outcome,
        pre_filter_flight_count=(data or {}).get("pre_filter_flight_count", 0),
        airport_filtered_flights=(data or {}).get("airport_filtered_flights", 0),
    )


def _process_subscription_locked(
    sub: dict,
    ensure_db: bool = True,
    preflight_result: dict | None = None,
    web_trigger: bool = False,
    manage_collection_round: bool = True,
    collection_round_id: str | None = None,
) -> bool:
    """Process one subscription once and send the generated notification."""
    preflight = preflight_result or evaluate_subscription_preflight(
        sub,
        today=_shanghai_today(),
    )
    if preflight.get("skip"):
        _log_preflight_skip(sub, preflight)
        safe_log("[订阅前置校验] 本轮检查=1 跳过=1")
        return True

    if ensure_db:
        init_db()

    round_id = collection_round_id or _make_round_id(sub)
    route = f"{sub['origin']}-{sub['destination']}"
    constraint_fp = constraint_fingerprint(sub)
    history_return_date = None
    if _as_bool(sub.get("round_trip", False)):
        history_return_date = sub.get("return_date") or sub.get(
            "hard_constraints", {}
        ).get("return_date")
    subscription_snapshot_id = _subscription_identifier(sub, route)
    constraint_history_since = get_constraint_epoch_boundary(
        route,
        sub["depart_date"],
        history_return_date,
        constraint_fp,
        subscription_id=subscription_snapshot_id,
    )
    constraint_history_limit = get_constraint_history_limit(
        route,
        sub["depart_date"],
        history_return_date,
        constraint_fp,
        subscription_id=subscription_snapshot_id,
        default_limit=14,
    )
    if constraint_history_since:
        safe_log(
            f"[约束桶] 订阅={subscription_snapshot_id} "
            f"当前={constraint_fp[:8]} 序列起点>{constraint_history_since} "
            f"样本上限={constraint_history_limit}"
        )
    logging.info(f"开始处理 {route}")
    agg = None
    managed_plan_active = False
    round_context_tokens = None
    collection_options = (
        _collection_plan_log_options() if manage_collection_round else {}
    )
    round_archive_started = False
    round_status = "failed"
    primary_failed = False
    if manage_collection_round:
        try:
            start_round_log_archive(round_id, root_dir=ROUND_LOG_ROOT)
            round_archive_started = True
        except Exception as exc:
            try:
                safe_log(f"[轮档失败] round_id={round_id} 原因={type(exc).__name__}:{exc}")
            except Exception:
                pass


    try:
        if manage_collection_round:
            print(f"[\u89c2\u6d4b\u8f6e\u6b21] round_id={round_id}")
            round_context_tokens = set_current_round(round_id)
            log_options = collection_options
            start_request_cache_round(
                round_id,
                track_usage=True,
                usage_path=API_USAGE_PATH,
                quota_budgets=log_options.get("quota_budgets"),
                workload_class=MANUAL_LIVE if web_trigger else UNKNOWN,
                entrypoint="web" if web_trigger else "single_subscription",
            )
            collection_plan = build_collection_plan(
                subscriptions=[sub],
                basket_requests=[],
                freshness_hours=log_options.get("freshness_hours", 6),
                fresh_scope=log_options.get("fresh_scope", "primary_only"),
            )
            activate_collection_plan(
                collection_plan.request_keys,
                panel_only_keys=collection_plan.panel_only_keys,
                freshness_hours=collection_plan.freshness_hours,
                fresh_scope=collection_plan.fresh_scope,
            )
            managed_plan_active = True
            collection_plan.log_summary(**log_options)
            collection_plan.execute()

        active_origins = _subscription_airports(
            sub, "origin_airports_active", "origin_airports", "origin"
        )
        active_dests = _subscription_airports(
            sub, "destination_airports_active", "destination_airports", "destination"
        )
        route_type = _subscription_route_type(sub, active_origins, active_dests)
        request_passengers = _subscription_passengers(sub)
        first_origin = _first_airport(active_origins, sub["origin"])
        first_dest = _first_airport(active_dests, sub["destination"])
        search_sources, enrichment_sources = build_default_sources(
            first_origin,
            first_dest,
            route_type=route_type,
        )
        agg = FlightAggregator(search_sources, enrichment_sources, route_type=route_type)
        print(f"[机场调试] 全部目的地机场={sub.get('destination_airports')}")
        print(f"[机场调试] 激活的目的地机场={sub.get('destination_airports_active')}")
        print(f"[机场调试] 实际采集用的机场={active_dests}")
        return_context = _return_phase_context(sub, _shanghai_today())
        if return_context is not None:
            completed = _process_return_phase(
                sub, return_context, agg, constraint_fp, route_type, request_passengers,
                collection_options, web_trigger=web_trigger,
            )
            round_status = "ok" if completed else "failed"
            return completed
        data = collect_for_airport_matrix(
            agg,
            active_origins,
            active_dests,
            sub["depart_date"],
            cabin_classes=sub.get("cabin_classes"),
            route_type=route_type,
            passengers=request_passengers,
        )

        outbound_outcome = _classify_leg_collection_outcome(data)
        empty_continuation_readonly = outbound_outcome in {"covered_empty", "filtered_empty"}
        if data is None or (not data.get("flights") and not empty_continuation_readonly):
            logging.error(f"{route} 采集返回空")
            source_errors = _source_error_items(agg, data)
            _log_subscription_failure(
                sub,
                source_errors=source_errors,
                reason="采集未返回有效航班",
            )
            if web_trigger:
                _notify_subscription_failure(
                    sub,
                    source_errors=source_errors,
                    reason="采集未返回有效航班",
                )
            return False

        run_collected_at = data.get("collected_at") or None
        normalized_flights = [
            _normalize_detail_flight(
                flight, flight.get("data_source") or flight.get("source")
            )
            for flight in data.get("flights", [])
        ]
        for flight in normalized_flights:
            flight["collected_at"] = flight.get("collected_at") or run_collected_at
        normalized_flights = _filter_data_to_airports(
            {"flights": normalized_flights},
            active_origins,
            active_dests,
        ).get("flights", [])
        flights = [
            flight
            for flight in normalized_flights
            if _valid_price(flight.get("price"))
        ]
        print(f"[价格检查] 有效价格航班: {len(flights)}/{len(normalized_flights)}")
        data["flights"] = flights
        data["total_count"] = len(flights)
        if not flights and outbound_outcome == "quoted":
            outbound_outcome = "filtered_empty"
            empty_continuation_readonly = True

        previous_prices = get_previous_snapshot_prices(
            route,
            sub["depart_date"],
            constraint_fingerprint=constraint_fp,
        )
        for flight in flights:
            combo = flight.get("flight_combo")
            if combo and combo in previous_prices:
                flight["previous_price"] = previous_prices[combo]
        save_raw_response(route, sub["depart_date"], data)
        logging.info(f"{route} 存储{data.get('total_count', 0)}个航班方案")

        preferences = subscription_preferences(sub)
        # R34：往返（含当天往返）在低价判断范围上归 round_trip；混舱属性不掩盖行程范围。
        low_price_trip_type = (
            "round_trip"
            if _as_bool(sub.get("round_trip", False))
            or _as_bool(
                sub.get("same_day_round_trip")
                or (sub.get("hard_constraints") or {}).get("same_day_round_trip")
            )
            else "one_way"
        )
        analysis = analyze_all_flights(
            flights,
            data.get("price_insights"),
            mode=sub.get("mode", "balanced"),
            priorities=sub.get("priorities"),
            user_preferences=preferences,
            hard_constraints=sub.get("hard_constraints", {}),
            departure_reference_now=_departure_reference_now(),
            low_price_trip_type=low_price_trip_type,
        )
        outbound_airport_coverage = _leg_airport_coverage(agg, data, "outbound")
        if empty_continuation_readonly:
            _attach_empty_leg_metadata(analysis, data, outbound_outcome)
        constraint_history_flights = _constraint_history_flights(analysis)
        if not empty_continuation_readonly and low_price_trip_type != "round_trip" and outbound_airport_coverage.get("complete", True):
            save_flight_details(route, sub["depart_date"], constraint_history_flights,
                                constraint_fingerprint=constraint_fp)
        lowest_price_history = get_lowest_price_history(
            route,
            sub["depart_date"],
            limit=constraint_history_limit,
            constraint_fingerprint=constraint_fp,
            include_metadata=True,
            since=constraint_history_since,
        )
        days_to_dept = (
            date.fromisoformat(sub["depart_date"]) - _shanghai_today()
        ).days
        current_min_price = (analysis.get("price_range") or [None])[0]
        raw_round_trip = sub.get("round_trip", False)
        raw_return_date = sub.get("return_date") or sub.get("hard_constraints", {}).get("return_date")
        round_trip, return_date = _as_bool(raw_round_trip), raw_return_date
        return_analysis, return_data = None, None
        return_outcome = None
        if round_trip and return_date:
            return_panel_only = empty_continuation_readonly
            return_data = collect_for_airport_matrix(
                agg, active_dests, active_origins, return_date,
                cabin_classes=sub.get("cabin_classes"), route_type=route_type,
                passengers=request_passengers, direction="return",
                **({"panel_only": True} if return_panel_only else {}),
            )
            return_source_errors = _source_error_items(agg, return_data)
            return_airport_coverage = _leg_airport_coverage(agg, return_data, "return")
            return_collected_at = (return_data or {}).get("collected_at") or None
            normalized_return_flights = [
                _normalize_detail_flight(flight, flight.get("data_source") or flight.get("source"))
                for flight in (return_data or {}).get("flights", [])
            ]
            for flight in normalized_return_flights:
                flight["collected_at"] = flight.get("collected_at") or return_collected_at
            normalized_return_flights = _filter_data_to_airports(
                {"flights": normalized_return_flights}, active_dests, active_origins,
            )["flights"]
            return_flights = [f for f in normalized_return_flights if _valid_price(f.get("price"))]
            returned_scope = None if return_data is None else {**return_data, "flights": return_flights}
            return_outcome = _classify_leg_collection_outcome(returned_scope, panel_only=return_panel_only)
            empty_continuation_readonly = empty_continuation_readonly or return_outcome != "quoted"
        price_calendar_result = None
        outbound_price_calendar = None
        calendar_cabin_class = (
            (sub.get("cabin_classes") or ["economy"])[0]
            if isinstance(sub.get("cabin_classes"), list)
            else (sub.get("cabin_classes") or "economy")
        )
        calendar_origin = _first_airport(active_origins, sub["origin"])
        calendar_dest = _first_airport(active_dests, sub["destination"])
        calendar_route = f"{calendar_origin}-{calendar_dest}"
        if not empty_continuation_readonly and current_min_price and is_domestic_route(calendar_origin, calendar_dest):
            try:
                calendar_source = _calendar_source_for_route(agg, calendar_origin, calendar_dest)
                if calendar_source:
                    print(f"[低价日历] 更新 {calendar_route} {sub['depart_date']}")
                    calendar = update_calendar(
                        calendar_route,
                        calendar_origin,
                        calendar_dest,
                        sub["depart_date"],
                        calendar_source,
                        cabin_class=calendar_cabin_class,
                        passengers=request_passengers,
                        round_id=get_current_round()[0],
                    )
                    outbound_price_calendar = calendar
                    price_calendar_result = analyze_price_calendar(
                        calendar,
                        sub["depart_date"],
                        current_min_price,
                    )
                    if len(active_origins) * len(active_dests) > 1:
                        price_calendar_result["coverage_scope_note"] = f"仅覆盖主机场组合({calendar_origin}→{calendar_dest})"
                    print(
                        "[低价日历] 完成: "
                        f"{len(price_calendar_result.get('rows') or [])}个日期, "
                        f"{len(price_calendar_result.get('savings') or [])}条省钱提示"
                    )
            except Exception as exc:
                print(f"[低价日历] 更新失败: {exc}")
        nearby_dates = collect_nearby_dates(
            agg,
            sub,
            cabin_classes=_reference_cabin_classes(sub),
            target_min_price=current_min_price,
            fresh_scope="primary_only" if empty_continuation_readonly else collection_options.get("fresh_scope", "primary_only"),
            **({"force_panel_only": True} if empty_continuation_readonly else {}),
        )
        analysis["days_to_dept"] = days_to_dept
        analysis["budget"] = sub.get("budget")
        analysis["budget_mode"] = sub.get("budget_mode", "fixed")
        analysis["goals"] = sub.get("goals", [])
        analysis["notification_goals"] = sub.get("notification_goals", {})
        analysis["hard_constraints"] = sub.get("hard_constraints", {})
        analysis["soft_preferences"] = sub.get("soft_preferences", {})
        analysis["defaults_applied"] = sub.get("defaults_applied", [])
        analysis["collected_at"] = run_collected_at
        analysis["nearby_dates"] = nearby_dates
        if price_calendar_result:
            analysis["price_calendar"] = price_calendar_result
        analysis["source_stats"] = data.get("source_stats", {})
        analysis["source_errors"] = []
        _merge_source_errors(analysis["source_errors"], data.get("source_errors", []), leg="outbound")
        analysis["collection_failures"] = []
        analysis["collection_freshness"] = data.get("collection_freshness", [])
        analysis["constraint_fingerprint"] = constraint_fp
        analysis["constraint_price_history"] = lowest_price_history
        analysis["dual_source_price_anomalies"] = data.get(
            "dual_source_price_anomalies", []
        )
        if not empty_continuation_readonly:
            analysis["price_position"] = price_position_description(
                current_min_price, lowest_price_history
            )
            analysis["waiting_risk"] = waiting_risk_description(
                lowest_price_history, current_min_price, days_to_dept
            )
            constraint_buy_wait_risk = calc_buy_vs_wait_risk(
                current_min_price, lowest_price_history, days_to_dept,
                analysis.get("ideal_price_pp_oneway", analysis.get("target_price_effective")),
            )
            analysis["buy_vs_wait_risk"] = _merge_constraint_history_trend(
                analysis.get("buy_vs_wait_risk"), constraint_buy_wait_risk,
            )
        print(f"[往返] round_trip={raw_round_trip}")
        print(f"[往返] return_date={raw_return_date}")

        if round_trip and return_date:
            return_route = f"{sub['destination']}-{sub['origin']}"
            return_origin = sub["destination"]
            return_dest = sub["origin"]
            print(f"[往返] 开始采集返程 {return_route} {return_date}")
            print(f"[DEBUG] 开始采集返程: {return_origin}→{return_dest} {return_date}")
            if return_outcome == "covered_empty" or return_airport_coverage.get("planned_pair_count", 0) > 1 or return_airport_coverage.get("complete") is False:
                data.setdefault("source_stats", {}).setdefault("_airport_coverage", {})["return"] = return_airport_coverage
            complete_history_coverage = (not empty_continuation_readonly
                                         and outbound_airport_coverage.get("complete", True)
                                         and return_airport_coverage.get("complete", True))
            if complete_history_coverage:
                save_flight_details(route, sub["depart_date"], constraint_history_flights,
                                    constraint_fingerprint=constraint_fp)
            _merge_source_errors(
                analysis["source_errors"],
                return_source_errors, leg="return",
            )
            print(
                f"[价格检查] 返程有效价格航班: "
                f"{len(return_flights)}/{len(normalized_return_flights)}"
            )
            print(f"[往返] 返程采集结果={len(return_flights)}个航班")
            print(f"[DEBUG] 返程采集完成: {len(return_flights)}个航班")
            if not return_flights and return_outcome not in {"covered_empty", "filtered_empty"}:
                collection_failure = _build_collection_leg_failure(
                    "return",
                    return_date,
                    active_dests,
                    active_origins,
                    return_source_errors,
                )
                collection_failure["return_outcome"] = return_outcome
                if not return_source_errors:
                    collection_failure["reason"] = "返程本次未取得完整查询证据"
                analysis["collection_failures"].append(collection_failure)
                safe_log(
                    f"[采集腿失败] 方向=返程 日期={return_date} "
                    f"原因={collection_failure['reason']} 结论=数据不完整"
                )
            if return_flights or return_outcome in {"covered_empty", "filtered_empty"}:
                save_raw_response(return_route, return_date, return_data)
                return_preferences = {
                    **preferences,
                    "direction": "return",
                    "departure_slots": sub.get("return_departure_slots"),
                    "arrival_slots": sub.get("return_arrival_slots"),
                    "preferred_departure_slots": sub.get("return_departure_slots"),
                    "preferred_arrival_slots": sub.get("return_arrival_slots"),
                }
                return_constraints = {
                    **(sub.get("hard_constraints", {}) or {}),
                    "direction": "return",
                    "departure_slots": sub.get("return_departure_slots"),
                    "arrival_slots": sub.get("return_arrival_slots"),
                    "preferred_departure_slots": sub.get("return_departure_slots"),
                    "preferred_arrival_slots": sub.get("return_arrival_slots"),
                }
                return_analysis = analyze_all_flights(
                    return_flights,
                    (return_data or {}).get("price_insights"),
                    mode=sub.get("mode", "balanced"),
                    priorities=sub.get("priorities"),
                    user_preferences=return_preferences,
                    hard_constraints=return_constraints,
                    departure_reference_now=_departure_reference_now(),
                    low_price_trip_type="round_trip",
                )
                return_constraint_history_flights = _constraint_history_flights(
                    return_analysis
                )
                if complete_history_coverage:
                    save_flight_details(return_route, return_date, return_constraint_history_flights,
                                        constraint_fingerprint=constraint_fp)
                return_analysis["dual_source_price_anomalies"] = (
                    return_data or {}
                ).get("dual_source_price_anomalies", [])
                return_analysis["source_errors"] = (return_data or {}).get(
                    "source_errors", []
                )
                return_analysis["collection_freshness"] = (return_data or {}).get(
                    "collection_freshness", []
                )
                _merge_source_errors(
                    analysis["source_errors"],
                    return_analysis.get("source_errors", []), leg="return",
                )
                return_min_price = (return_analysis.get("price_range") or [None])[0]
                if not empty_continuation_readonly and price_calendar_result and outbound_price_calendar and return_min_price:
                    try:
                        return_calendar_origin = calendar_dest
                        return_calendar_dest = calendar_origin
                        return_calendar_route = f"{return_calendar_origin}-{return_calendar_dest}"
                        return_calendar_source = _calendar_source_for_route(
                            agg, return_calendar_origin, return_calendar_dest
                        )
                        if return_calendar_source and is_domestic_route(
                            return_calendar_origin, return_calendar_dest
                        ):
                            print(f"[低价日历] 更新返程固定日 {return_calendar_route} {return_date}")
                            return_calendar = update_calendar(
                                return_calendar_route,
                                return_calendar_origin,
                                return_calendar_dest,
                                return_date,
                                return_calendar_source,
                                cabin_class=calendar_cabin_class,
                                passengers=request_passengers,
                            )
                            price_calendar_result = analyze_price_calendar(
                                outbound_price_calendar,
                                sub["depart_date"],
                                current_min_price,
                                round_trip=True,
                                return_calendar=return_calendar,
                                return_date=return_date,
                            )
                            if len(active_origins) * len(active_dests) > 1:
                                price_calendar_result["coverage_scope_note"] = (
                                    f"仅覆盖主机场组合(去程{calendar_origin}→{calendar_dest} / "
                                    f"返程{calendar_dest}→{calendar_origin})")
                            analysis["price_calendar"] = price_calendar_result
                            print(
                                "[低价日历] 往返参考价完成: "
                                f"{len(price_calendar_result.get('rows') or [])}个日期"
                            )
                    except Exception as exc:
                        print(f"[低价日历] 返程固定日更新失败,保留单程趋势: {exc}")
                return_sub = {
                    **sub,
                    "origin": sub["destination"],
                    "destination": sub["origin"],
                    "origin_airports": active_dests,
                    "origin_airports_active": active_dests,
                    "destination_airports": active_origins,
                    "destination_airports_active": active_origins,
                    "depart_date": return_date,
                    "date_flexibility": sub.get("return_date_flexibility", 0),
                }
                return_nearby_dates = collect_nearby_dates(
                    agg,
                    return_sub,
                    cabin_classes=_reference_cabin_classes(sub),
                    target_min_price=return_min_price,
                    fresh_scope="primary_only" if empty_continuation_readonly else collection_options.get(
                        "fresh_scope",
                        "primary_only",
                    ),
                    **({"force_panel_only": True} if empty_continuation_readonly else {}),
                )
                return_analysis["days_to_dept"] = (
                    date.fromisoformat(return_date) - _shanghai_today()
                ).days
                return_analysis["collected_at"] = return_collected_at
                return_analysis["nearby_dates"] = return_nearby_dates
                analysis["return_analysis"] = return_analysis
                if empty_continuation_readonly:
                    _attach_empty_leg_metadata(return_analysis, return_data, return_outcome)
            if return_analysis is not None and not empty_continuation_readonly:
                round_trip_analysis = analyze_round_trip(
                    analysis,
                    return_analysis,
                    target_price=sub.get("target_price"),
                    max_budget=sub.get("max_budget"),
                    emit_diagnostics=False,
                )
                if (
                    round_trip_analysis.get("same_day_time_conflict")
                    and (
                        sub.get("same_day_round_trip")
                        or (sub.get("hard_constraints") or {}).get("same_day_round_trip")
                    )
                ):
                    try:
                        previous_depart_date = (
                            date.fromisoformat(sub["depart_date"]) - timedelta(days=1)
                        ).isoformat()
                        print(f"[当天往返备选] 补采前一晚去程 {previous_depart_date}")
                        analysis["previous_day_flights"] = _collect_same_day_fallback_flights(
                            agg,
                            active_origins,
                            active_dests,
                            previous_depart_date,
                            cabin_classes=_reference_cabin_classes(sub),
                            route_type=route_type,
                            passengers=request_passengers,
                            request_reason="前一晚备选",
                        )
                    except Exception as exc:
                        print(f"[当天往返备选] 前一晚去程补采失败: {exc}")
                    try:
                        next_return_date = (
                            date.fromisoformat(return_date) + timedelta(days=1)
                        ).isoformat()
                        print(f"[当天往返备选] 补采次日返程 {next_return_date}")
                        return_analysis["next_day_flights"] = _collect_same_day_fallback_flights(
                            agg,
                            active_dests,
                            active_origins,
                            next_return_date,
                            cabin_classes=_reference_cabin_classes(sub),
                            route_type=route_type,
                            passengers=request_passengers,
                            request_reason="次日返程备选",
                        )
                    except Exception as exc:
                        print(f"[当天往返备选] 次日返程补采失败: {exc}")
                    fallback_coverage = getattr(agg, "last_same_day_fallback_coverage", {})
                    if isinstance(fallback_coverage, dict):
                        visible_coverage = [
                            value for value in fallback_coverage.values()
                            if isinstance(value, dict)
                            and (value.get("planned_pair_count", 0) > 1 or value.get("complete") is False)
                        ]
                        if visible_coverage:
                            data.setdefault("source_stats", {})["_same_day_fallback_coverage"] = visible_coverage
                mixed_history = round_trip_analysis.get("mixed_cabin_history") or {}
                snapshot_outbound = mixed_history.get("outbound") or round_trip_analysis.get("outbound_min")
                snapshot_return = mixed_history.get("return") or round_trip_analysis.get("return_min")
                snapshot_total = mixed_history.get("total") or round_trip_analysis.get("total_min")
                if complete_history_coverage:
                    save_roundtrip_snapshot(
                        route,
                        sub["depart_date"],
                        return_date,
                        snapshot_outbound,
                        snapshot_return,
                        snapshot_total,
                        datetime.now().isoformat(),
                        constraint_fingerprint=constraint_fp,
                        sources=(mixed_history.get("sources") or sorted(
                            set(
                                _sources_for_price(
                                    constraint_history_flights,
                                    round_trip_analysis.get("outbound_min"),
                                )
                            )
                            | set(
                                _sources_for_price(
                                    return_constraint_history_flights,
                                    round_trip_analysis.get("return_min"),
                                )
                            )
                        )),
                    )
                roundtrip_history = get_roundtrip_price_history(
                    route,
                    sub["depart_date"],
                    return_date,
                    constraint_history_limit,
                    constraint_fingerprint=constraint_fp,
                    since=constraint_history_since,
                )
                roundtrip_current = snapshot_total
                analysis["price_position"] = price_position_description(
                    roundtrip_current,
                    roundtrip_history,
                )
                analysis["waiting_risk"] = waiting_risk_description(
                    roundtrip_history,
                    roundtrip_current,
                    days_to_dept,
                )
                analysis["round_trip_analysis"] = analyze_round_trip(
                    analysis,
                    return_analysis,
                    target_price=sub.get("target_price"),
                    max_budget=sub.get("max_budget"),
                    history=roundtrip_history,
                )
                analysis["round_trip"] = True
                print("[往返] return_analysis 已传入 notification payload")
            elif return_analysis is None:
                print("[往返] 返程采集为空，无法生成 return_analysis")
            if empty_continuation_readonly:
                analysis["round_trip"] = True
                analysis["return_collection_outcome"] = return_outcome
                if return_analysis is None and return_airport_coverage:
                    analysis["return_airport_coverage"] = return_airport_coverage
            print(f"[DEBUG] 返程analysis是否存在: {return_analysis is not None}")
        elif round_trip:
            print("[往返] 缺少 return_date，跳过返程采集")
            print(f"[DEBUG] 返程analysis是否存在: {return_analysis is not None}")

        budget_strategy = (analysis.get("budget_strategy") or (sub.get("hard_constraints") or {}).get("budget_strategy")
                           or sub.get("budget_strategy"))
        if budget_strategy == "low_price_alert" and low_price_trip_type in {"one_way", "round_trip"}:
            analysis["budget_strategy"] = budget_strategy
            offer = build_current_low_price_offer(sub, {"outbound":analysis, "return":return_analysis},
                {"outbound":data, "return":return_data}, trip_type=low_price_trip_type, route_type=route_type,
                origins=active_origins, destinations=active_dests, passengers=request_passengers,
                constraint_fp=constraint_fp)
            context = offer
            if offer["can_evaluate_current"]:
                since = canonicalize_observed_at(constraint_history_since).observed_at_utc if constraint_history_since else ""
                context = evaluate_and_persist_low_price_alert(offer, since_utc=since, limit=constraint_history_limit or 14)
                context.update(selected_flights=offer["selected_flights"], price_scope=offer["price_scope"],
                               cabin_scope=offer["cabin_scope"])
            apply_low_price_evaluation(analysis, context)

        if not empty_continuation_readonly:
            signal_record = log_signal(
                route=route, depart_date=sub["depart_date"], analysis_result=analysis,
                price_insights=data.get("price_insights"),
            )
            analysis["confidence"] = signal_record.get("confidence")
        health_cabin_class = (
            "business"
            if str(
                (sub.get("hard_constraints") or {}).get("cabin_arrangement")
                or sub.get("cabin_arrangement")
                or ""
            ).strip()
            == "business_all"
            else "economy"
        )
        analysis["system_health"] = _safe_system_health_check(
            source_stats=data.get("source_stats", {}),
            flights=flights,
            analysis_result=analysis,
            route_type=route_type,
            cabin_class=health_cabin_class,
            run_collected_at=run_collected_at,
        )
        _append_analysis_log_safely(analysis)

        if _should_skip_low_price_alert(sub, analysis):
            if analysis.get("low_price_alert_state") == "unknown":
                # R34：无法判断 -> 一次性能力提示（同订阅同配置去重），不发完整行情。
                _handle_low_price_unknown(
                    sub,
                    analysis,
                    active_origins=active_origins,
                    active_dests=active_dests,
                    constraint_fp=constraint_fp,
                    round_trip=round_trip,
                    return_date=return_date,
                    passengers=request_passengers,
                    search_sources=search_sources,
                )
            else:
                print("[推送] 当前价格未进入低价区间，按订阅策略跳过推送")
            round_status = "ok"
            safe_log("[推送] 按低价提醒策略静默结束（未发送完整行情通知）")
            return True

        data_freshness_legs = [
            {**item, "direction": "去程"}
            for item in (analysis.get("collection_freshness") or [])
            if isinstance(item, dict)
        ]
        data_freshness_legs.extend(
            {
                **item,
                "direction": "返程",
            }
            for item in ((return_analysis or {}).get("collection_freshness") or [])
            if isinstance(item, dict)
        )
        message_kwargs = {
            "analysis_result": analysis,
            "outbound_analysis": analysis,
            "return_analysis": return_analysis,
            "route_info": {
                "origin": sub["origin"],
                "origin_type": sub.get("origin_type"),
                "origin_airports": sub.get("origin_airports"),
                "origin_airports_active": active_origins,
                "origin_airport_preference": sub.get("origin_airport_preference", "all"),
                "destination": sub["destination"],
                "destination_type": sub.get("destination_type"),
                "destination_airports": sub.get("destination_airports"),
                "destination_airports_active": active_dests,
                "depart_date": sub["depart_date"],
                "cabin_classes": sub.get("cabin_classes"),
                "mode": sub.get("mode", "balanced"),
                "priorities": sub.get("priorities"),
                "budget": sub.get("budget"),
                "budget_mode": sub.get("budget_mode"),
                "return_date": return_date,
                "return_date_flexibility": sub.get("return_date_flexibility", 0),
                "round_trip": round_trip,
                "date_flexibility": sub.get("date_flexibility", 0),
                "direct_only": sub.get("direct_only", "flexible"),
                "transfer_policy": sub.get("transfer_policy", "reasonable"),
                "red_eye": sub.get("red_eye", "reject"),
                "red_eye_policy": sub.get("red_eye_policy", "not_allowed"),
                "departure_time_policy": sub.get("departure_time_policy", "after_06"),
                "arrival_time_policy": sub.get("arrival_time_policy", "any"),
                "need_baggage": sub.get("need_baggage", "unknown"),
                "refund_flexibility": sub.get("refund_flexibility", "unknown"),
                "trip_type": sub.get("trip_type", "tourism"),
                "companions": sub.get("companions", "solo"),
                "price_sensitivity": sub.get("price_sensitivity", "low"),
                "trip_rigidity": sub.get("trip_rigidity", "confirmed"),
                "goals": sub.get("goals", []),
                "max_budget": sub.get("max_budget"),
                "max_budget_mode": sub.get("max_budget_mode"),
                "target_price": sub.get("target_price"),
                "target_price_mode": sub.get("target_price_mode"),
                "budget_scope": sub.get("budget_scope"),
                "max_budget_scope": sub.get("max_budget_scope", sub.get("budget_scope", "per_person")),
                "target_price_scope": sub.get("target_price_scope", sub.get("budget_scope", "per_person")),
                "hard_constraints": sub.get("hard_constraints", {}),
                "soft_preferences": sub.get("soft_preferences", {}),
                "notification_goals": sub.get("notification_goals", {}),
                "nearby_dates": nearby_dates,
                "price_calendar": price_calendar_result,
                "same_day_fallback_coverage": data.get("source_stats", {}).get("_same_day_fallback_coverage", []),
                "previous_prices": previous_prices,
                "lowest_price_history": lowest_price_history,
                "source_stats": data.get("source_stats", {}),
                "source_errors": analysis.get("source_errors", []),
                "collection_failures": analysis.get("collection_failures", []),
                "collected_at": run_collected_at,
                "data_freshness": {"legs": data_freshness_legs},
                "constraint_fingerprint": constraint_fp,
            },
            "source_stats": data.get("source_stats"),
            "price_insights": data.get("price_insights"),
        }
        message_kwargs["route_info"]["tcurve"] = _notification_tcurve(
            message_kwargs["route_info"]
        )
        forecast_result = _notification_forecast(message_kwargs["route_info"])
        if forecast_result.get("eligible"):
            message_kwargs["route_info"]["forecast"] = forecast_result
        message_kwargs["route_info"]["provenance_context"] = (
            _notification_provenance_context(message_kwargs["route_info"])
        )
        print(f"[DEBUG] 传给notifier的参数keys: {list(message_kwargs.keys())}")
        if not _deliver_notification(sub, route, message_kwargs):
            logging.warning(f"{route} 未能完成任何主动推送")
            _log_subscription_failure(sub, reason="通知未发送成功")
            return False
        logging.info(f"{route} 已推送方案对比表")
        round_status = "ok"
        return True

    except Exception as e:
        try:
            try:
                print(f"[处理失败] {type(e).__name__}: {e}")
                print(traceback.format_exc())
                logging.error(f"{route} 处理失败: {e}", exc_info=True)
            except Exception:
                pass
            _log_subscription_failure(
                sub,
                source_errors=_source_error_items(agg),
                reason=f"{type(e).__name__}: {e}",
            )
        except BaseException:
            # R11：失败处理本身再抛错时同样算主体失败，收尾异常不得顶替它。
            primary_failed = True
            raise
        return False
    except BaseException:
        primary_failed = True
        raise


    finally:
        if manage_collection_round:
            # R11：收尾逐步保护，任一步失败不妨碍后续清理与关闭轮档。
            cleanup = RoundCleanup(round_id)
            cleanup.step("请求统计与台账核对", print_request_cache_stats)
            if managed_plan_active:
                cleanup.step("解除采集计划", deactivate_collection_plan)
            if round_context_tokens is not None:
                cleanup.step("恢复轮次上下文", reset_current_round, round_context_tokens)
            cleanup.step("日志保留演练", log_retention_dry_run, BASE_DIR, config_path=CONFIG_PATH)
            if round_archive_started:
                try:
                    end_round_log_archive(status=cleanup.status(round_status))
                except Exception as exc:
                    try:
                        safe_log(f"[轮档失败] round_id={round_id} 关闭失败={type(exc).__name__}:{exc}")
                    except Exception:
                        pass
            if not primary_failed:
                cleanup.raise_first_failure()


_BATCH_OUTCOME_SINK: ContextVar[dict | None] = ContextVar("batch_outcome_sink", default=None)


def run(sync_remote: bool = True):
    round_id = _make_collection_round_id()
    singleflight = acquire_collection_singleflight(round_id)
    if not singleflight.acquired:
        return collection_busy_status(singleflight, entrypoint="batch")
    outcome: dict[str, object] = {}
    sink_token = _BATCH_OUTCOME_SINK.set(outcome)
    try:
        _run_locked(sync_remote=sync_remote, round_id=round_id)
        return outcome or {"status": "ok", "round_id": round_id}
    finally:
        _BATCH_OUTCOME_SINK.reset(sink_token)
        singleflight.release()


def _process_scheduled_subscription(
    sub: dict,
    *,
    preflight: dict,
    round_id: str,
):
    """处理批量轮中的一条订阅，并覆盖此前 Web busy 状态。"""

    startup_state = {"status": None, "holder_round_id": round_id}

    def persist_attempt(*, status: str, holder_round_id, at=None) -> bool:
        try:
            return record_subscription_attempt(
                sub,
                status=status,
                holder_round_id=holder_round_id,
                entrypoint="batch",
                at=at,
                path=SUBSCRIPTIONS_PATH,
                logger=safe_log,
            )
        except Exception as exc:
            safe_log(
                f"[采集启动握手] 状态落盘失败 status={status} "
                f"原因={type(exc).__name__}:{exc}"
            )
            return False

    def report_startup(payload):
        source = payload if isinstance(payload, dict) else {}
        startup_state["status"] = str(source.get("status") or "startup_error")
        startup_state["holder_round_id"] = source.get("holder_round_id") or round_id
        persist_attempt(
            status=startup_state["status"],
            holder_round_id=startup_state["holder_round_id"],
            at=source.get("at"),
        )

    try:
        result = process_subscription(
            sub,
            ensure_db=False,
            preflight_result=preflight,
            manage_collection_round=False,
            collection_round_id=round_id,
            startup_callback=report_startup,
        )
    except Exception:
        if startup_state["status"] == "started":
            persist_attempt(
                status="failed",
                holder_round_id=startup_state["holder_round_id"],
            )
        raise

    if startup_state["status"] == "started":
        persist_attempt(
            status="success" if result is True else "failed",
            holder_round_id=startup_state["holder_round_id"],
        )
    return result


def _preflight_summary_line(checked: int, skipped: int, failed: int) -> str:
    """[订阅前置校验] 汇总行；没有预检失败时与原格式逐字相同。"""
    return f"[订阅前置校验] 本轮检查={checked} 跳过={skipped}" + (f" 预检失败={failed}" if failed else "")


def _batch_result_line(success: int, failed: int, exceptions: int, skipped: int,
                       preflight_failed: int, status: str) -> str:
    """[批次结果] 汇总行；没有预检失败时与原格式逐字相同。"""
    return (
        f"[批次结果] 订阅处理 成功={success} 失败={failed}(其中异常={exceptions}) 前置跳过={skipped}"
        + (f" 预检失败={preflight_failed}" if preflight_failed else "")
        + f" status={status}"
    )


def _cli_exit_code_from_run_result(result) -> int:
    if result is False:
        return EXIT_BATCH_FAILED
    if isinstance(result, dict):
        status = str(result.get("status") or "").strip().lower()
        if status == "busy":
            return EXIT_SINGLEFLIGHT_BUSY
        if status in {"failed", "partial"}:
            return EXIT_BATCH_FAILED
        return EXIT_OK
    return EXIT_OK


def run_cli(sync_remote: bool = True) -> int:
    """定时命令入口：同步与初始化之前先确认订阅文件存在；缺失时以 EXIT_SUBSCRIPTIONS_MISSING 结束(R9-1)，
    并经全局 PushPlus 尽力发一次运维告警(R9-2)；告警结果不改变退出码。
    """
    try:
        require_subscriptions_file(SUBSCRIPTIONS_PATH)
        result = run(sync_remote=sync_remote)
    except SubscriptionInputMissing as exc:
        try:
            safe_log(subscription_input_missing_line(exc))
        except Exception:
            pass
        try:
            alert_subscription_input_missing(SUBSCRIPTIONS_PATH)
        except Exception as alert_exc:  # 告警失败不改变缺失结论(R9-2)
            try:
                safe_log(f"[运维告警] 调用失败 原因={type(alert_exc).__name__}")
            except Exception:
                pass
        return EXIT_SUBSCRIPTIONS_MISSING
    exit_code = _cli_exit_code_from_run_result(result)
    if exit_code == EXIT_SINGLEFLIGHT_BUSY:
        try:
            safe_log(f"[计划任务] 本轮因单飞锁占用跳过 status=busy exit_code={exit_code}")
        except Exception:
            pass
    elif exit_code != EXIT_OK:
        status = result.get("status") if isinstance(result, dict) else "failed"
        try:
            safe_log(f"[计划任务] 批次未全部成功 status={status} exit_code={exit_code}")
        except Exception:
            pass
    return exit_code


def _run_locked(*, sync_remote: bool, round_id: str):
    outcome_sink = _BATCH_OUTCOME_SINK.get()
    if sync_remote:
        try:
            sync_subscriptions()
        except SubscriptionInputMissing:
            raise
        except Exception as exc:
            try:
                logging.error(f"PythonAnywhere 订阅同步失败: {exc}")
                print(f"[sync] PythonAnywhere 订阅同步失败，继续处理本地订阅: {exc}")
            except Exception:
                pass

    # 初始化
    init_db()
    try:
        compensate_pending_notifications()
    except Exception as exc:
        try:
            safe_log(f"[渠道补偿] 执行异常 原因={type(exc).__name__}")
        except Exception:
            pass
    load_failures: list[dict] = []
    subscriptions = load_file_subscriptions(failures=load_failures)
    if not subscriptions and not load_failures:
        print("暂无订阅，请通过表单添加")
        logging.info("暂无订阅，请通过表单添加")
        safe_log("[订阅前置校验] 本轮检查=0 跳过=0")
        _run_basket_sentinel_for_main([])
        if outcome_sink is not None:
            outcome_sink.update(status="ok", round_id=round_id, checked=0, skipped=0,
                                preflight_failed=0, success=0, failed=0, exceptions=0)
        return

    # 本轮检查数 = 前置跳过 + 预检失败 + 进入处理；加载时规范化失败的订阅计入检查数与预检失败
    preflight_checked = len(load_failures)
    preflight_skipped = 0
    preflight_failed = len(load_failures)
    current_day = _shanghai_today()
    ready: list[tuple[dict, dict]] = []
    for sub in subscriptions:
        preflight_checked += 1
        try:
            preflight = evaluate_subscription_preflight(sub, today=current_day)
        except Exception as exc:
            preflight_failed += 1
            _log_subscription_failure(
                sub,
                reason=f"前置校验失败: {type(exc).__name__}: {exc}",
            )
            continue
        if preflight.get("skip"):
            preflight_skipped += 1
            _log_preflight_skip(sub, preflight)
            continue
        ready.append((sub, preflight))

    if not ready:
        if preflight_failed:
            safe_log(_batch_result_line(0, 0, 0, preflight_skipped, preflight_failed, "failed"))
        safe_log(_preflight_summary_line(preflight_checked, preflight_skipped, preflight_failed))
        _run_basket_sentinel_for_main(subscriptions)
        if outcome_sink is not None:
            outcome_sink.update(status="failed" if preflight_failed else "ok", round_id=round_id,
                                checked=preflight_checked, skipped=preflight_skipped,
                                preflight_failed=preflight_failed, success=0, failed=0, exceptions=0)
        return

    round_status = "failed"
    round_archive_started = False
    try:
        start_round_log_archive(round_id, root_dir=ROUND_LOG_ROOT)
        round_archive_started = True
    except Exception as exc:
        try:
            safe_log(f"[轮档失败] round_id={round_id} 原因={type(exc).__name__}:{exc}")
        except Exception:
            pass
    plan_active = False
    round_context_tokens = None
    primary_failed = False
    try:
        print(f"[观测轮次] round_id={round_id}")
        round_context_tokens = set_current_round(round_id)
        log_options = _collection_plan_log_options()
        start_request_cache_round(
            round_id,
            track_usage=True,
            usage_path=API_USAGE_PATH,
            quota_budgets=log_options.get("quota_budgets"),
            workload_class=SCHEDULED_USER_MONITOR,
            entrypoint="scheduled_batch",
        )
        collection_plan = build_collection_plan(
            subscriptions=[sub for sub, _ in ready],
            basket_requests=[],
            freshness_hours=log_options.get("freshness_hours", 6),
            fresh_scope=log_options.get("fresh_scope", "primary_only"),
        )
        activate_collection_plan(
            collection_plan.request_keys,
            panel_only_keys=collection_plan.panel_only_keys,
            freshness_hours=collection_plan.freshness_hours,
            fresh_scope=collection_plan.fresh_scope,
        )
        plan_active = True
        collection_plan.log_summary(**log_options)
        collection_plan.execute()

        processed_success = 0
        processed_failed = 0
        processing_exceptions = 0
        for sub, preflight in ready:
            try:
                result = _process_scheduled_subscription(
                    sub,
                    preflight=preflight,
                    round_id=round_id,
                )
                if result is True:
                    processed_success += 1
                else:
                    processed_failed += 1
            except Exception as exc:
                processed_failed += 1
                processing_exceptions += 1
                try:
                    _log_subscription_failure(sub, reason=f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
                try:
                    print(traceback.format_exc())
                    logging.error(
                        f"订阅处理失败 {_subscription_label(sub)}: {exc}",
                        exc_info=True,
                    )
                except Exception:
                    pass
                continue
        round_status = (
            "ok" if processed_failed + preflight_failed == 0 else "partial" if processed_success else "failed"
        )
        try:
            safe_log(_batch_result_line(processed_success, processed_failed, processing_exceptions,
                                        preflight_skipped, preflight_failed, round_status))
        except Exception:
            pass
        if outcome_sink is not None:
            outcome_sink.update(status=round_status, round_id=round_id, checked=preflight_checked,
                                skipped=preflight_skipped, preflight_failed=preflight_failed,
                                success=processed_success, failed=processed_failed, exceptions=processing_exceptions)
    except BaseException:
        primary_failed = True
        raise
    finally:
        # R11：收尾逐步保护，任一步失败不妨碍后续清理与关闭轮档。
        cleanup = RoundCleanup(round_id)
        if round_context_tokens is not None:
            cleanup.step("恢复轮次上下文", reset_current_round, round_context_tokens)
        cleanup.step("请求统计与台账核对", print_request_cache_stats)
        cleanup.step("篮子哨兵", _run_basket_sentinel_for_main, subscriptions)
        if plan_active:
            cleanup.step("解除采集计划", deactivate_collection_plan)
        cleanup.step("日志保留演练", log_retention_dry_run, BASE_DIR, config_path=CONFIG_PATH)
        if round_archive_started:
            try:
                end_round_log_archive(status=cleanup.status(round_status))
            except Exception as exc:
                try:
                    safe_log(f"[轮档失败] round_id={round_id} 关闭失败={type(exc).__name__}:{exc}")
                except Exception:
                    pass
        if not primary_failed:
            cleanup.raise_first_failure()

    try:
        safe_log(_preflight_summary_line(preflight_checked, preflight_skipped, preflight_failed))
        logging.info("本轮执行完成")
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(run_cli())
