"""Local delivery receipts with bounded history and lossless unresolved work."""
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import itertools
import json
import os
import re
from pathlib import Path
from threading import RLock
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from airlines import LCC_POLICIES
from atomic_json_store import (
    JSON_READ_ERRORS,
    JsonStoreReadError,
    check_json_nesting,
    read_json,
    replace_lone_surrogates,
    write_text_atomic,
)
from local_file_lock import file_lock
from log_utils import redact_text, safe_log_json


SCHEMA = "delivery_receipts_v1"
MAX_STORED_EVENTS = 200
MAX_STORED_BASELINES = 500
MAX_COMPENSATION_ATTEMPTS = 3
DEFAULT_EVENT_TTL_SECONDS = 12 * 3600
_PRIVACY_LEVELS = ("full", "redacted", "minimal")
_PRIVACY_KEYS = ("privacy_level", "notification_privacy_level")
CHANNELS = ("email", "pushplus")
ACTIVE_COMPENSATION_STATES = frozenset({"pending", "manual_review_blocked"})
SETTLED_COMPENSATION_STATES = frozenset({
    "none", "compensated", "exhausted", "cancelled", "expired", "superseded",
})
_CAPACITY_COUNTS = (
    "active_count", "pending_count", "blocked_count", "settled_count", "stored_count",
    "overflow_count", "max_stored_events",
)
UNKNOWN_ERRORS = {
    "TimeoutError", "ReadTimeout", "WriteTimeout", "PoolTimeout", "RemoteProtocolError",
    "SMTPServerDisconnected", "EOFError", "ConnectionResetError", "BrokenPipeError",
}
_ATTEMPT = ContextVar("delivery_attempt", default=None)
_SNAPSHOT = ContextVar("delivery_snapshot_receipt", default=None)
_PROCESS_BOOT_ID = uuid4().hex
_ORIGINATION_COUNTER = itertools.count(1)
_MEMORY_LEDGERS = {}
_MEMORY_LOCK = RLock()
_RECENT = []


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def email_recipient_fingerprint(email) -> str:
    norm = str(email or "").strip().lower()
    return hashlib.sha256(f"email:{norm}".encode("utf-8")).hexdigest() if norm else ""


def pushplus_recipient_fingerprint(goals=None, env=None) -> str:
    goals = goals if isinstance(goals, Mapping) else {}
    env_map = os.environ if env is None else env
    token = str(goals.get("pushplus_token") or env_map.get("PUSHPLUS_TOKEN") or "").strip()
    topic = str(goals.get("pushplus_topic") or goals.get("topic") or "").strip()
    if not token and not topic:
        return ""
    return hashlib.sha256(f"pushplus:{token}|topic:{topic}".encode("utf-8")).hexdigest()


def _quote_observed_at(frame):
    for field in ("raw_payload", "delivery_payload"):
        payload = frame.get(field)
        if not isinstance(payload, Mapping):
            continue
        freshness = payload.get("data_freshness")
        for value in (payload.get("collected_at"),
                      freshness.get("collected_at") if isinstance(freshness, Mapping) else None):
            if value and str(value).strip() not in ("", "时间待确认"):
                return value
    return None


def _utc_time(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def event_expired(event, now_iso):
    created = _utc_time(event.get("created_at"))
    now = _utc_time(now_iso)
    return created is None or now is None or (now - created).total_seconds() > DEFAULT_EVENT_TTL_SECONDS


_CHANNEL_STATUSES = frozenset({"not_selected", "accepted", "not_attempted", "rejected", "timeout_unknown"})
_COMPENSATION_STATES = ACTIVE_COMPENSATION_STATES | SETTLED_COMPENSATION_STATES


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def inspect_receipt_event(event):
    """Validate only the envelope; version, privacy and TTL have their own gates."""
    if not isinstance(event, dict):
        return "not_object"
    if event.get("corrupt_entry") is True and "subscription_id" not in event:
        return "quarantined"
    for key in ("event_id", "subscription_id", "route"):
        if not _nonblank(event.get(key)):
            return "invalid_" + key
    channels = event.get("channels")
    if not isinstance(channels, dict) or set(channels) != set(CHANNELS):
        return "invalid_channels"
    for state in channels.values():
        if not isinstance(state, dict):
            return "invalid_channel_state"
        status = state.get("status")
        compensation = state.get("compensation_state")
        attempts = state.get("compensation_attempts")
        recipient = state.get("recipient_fingerprint")
        if (not isinstance(status, str) or status not in _CHANNEL_STATUSES
                or not isinstance(compensation, str) or compensation not in _COMPENSATION_STATES
                or type(attempts) is not int or attempts < 0
                or (recipient is not None and not isinstance(recipient, str))
                or ("claim_attempt_id" in state and not _nonblank(state["claim_attempt_id"]))):
            return "invalid_channel_state"
    if (channels["pushplus"]["compensation_state"] == "pending"
            and not isinstance(event.get("pushplus_title"), str)):
        return "invalid_pushplus_title"
    return None


def duplicate_event_ids(events):
    seen, duplicates = set(), set()
    for event in events:
        if isinstance(event, dict) and _nonblank(key := event.get("event_id")):
            if key in seen:
                duplicates.add(key)
            seen.add(key)
    return duplicates


def receipt_issues(events):
    duplicates = duplicate_event_ids(events)
    issues = {}
    for index, event in enumerate(events):
        key = event.get("event_id") if isinstance(event, dict) else None
        if isinstance(key, str) and key in duplicates:
            issues[index] = "duplicate_event_id"
        elif reason := inspect_receipt_event(event):
            issues[index] = reason
    return issues


def _blocked_channels(event):
    channels = event.get("channels") if isinstance(event, Mapping) else None
    if isinstance(channels, Mapping):
        for name in CHANNELS:
            if is_manual_review_blocked(channels.get(name)):
                yield name


def has_blocked_channel(event):
    return any(_blocked_channels(event))


def _quarantine(event):
    # A tombstone never carries dispatch data. Keep indistinguishable IDs
    # indistinguishable, even when one sibling later rotates out of history.
    key = event.get("event_id") if isinstance(event, dict) else None
    digest = None
    if _nonblank(key):
        if inspect_receipt_event(event) == "quarantined" and re.fullmatch(r"isolated-[a-f0-9]{32}", key):
            digest = key
        else:
            digest = "isolated-" + hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    channels = {name: dict(status="timeout_unknown", compensation_state="manual_review_blocked")
                for name in _blocked_channels(event)}
    return dict(corrupt_entry=True, event_id=digest, channels=channels)


def _isolated_events(events):
    """Only for writes or redacted review; an idle scan never repairs the ledger."""
    issues = receipt_issues(events)
    return [_quarantine(e) if i in issues else e for i, e in enumerate(events)]


def newer_event(events, index):
    """Prefer append sequence. Legacy receipts are ordered by UTC instant, then position."""
    issues = receipt_issues(events)
    if index in issues:
        return None
    newest = index
    for pos, other in enumerate(events):
        if pos == index or pos in issues or other["subscription_id"] != events[index]["subscription_id"]:
            continue
        previous = events[newest]
        a, b = previous.get("event_seq"), other.get("event_seq")
        if type(a) is not int or type(b) is not int:
            a, b = _utc_time(previous.get("created_at")), _utc_time(other.get("created_at"))
            if a is None or b is None:
                continue
        if (b, pos) > (a, newest):
            newest = pos
    return events[newest] if newest != index else None


def strip_detail_token_from_payload(payload):
    """Keep the stable detail target, never its send-time access token."""
    if payload is None:
        return None
    if not isinstance(payload, Mapping):
        return deepcopy(payload)
    clean = deepcopy(dict(payload))
    url = clean.get("detail_url")
    if isinstance(url, str) and url:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        kept = [(key, value) for key, value in pairs if key != "token"]
        if len(kept) != len(pairs):
            query = urlencode(kept, doseq=True, quote_via=quote)
            clean["detail_url"] = urlunsplit(parts._replace(query=query))
    return clean


def begin_attempt(raw_payload, delivery_payload=None):
    raw = strip_detail_token_from_payload(raw_payload)
    delivery = deepcopy(raw) if delivery_payload is None else strip_detail_token_from_payload(delivery_payload)
    created_at = timestamp()
    origination_seq = next(_ORIGINATION_COUNTER)
    _SNAPSHOT.set(None)
    _ATTEMPT.set(dict(
        created_at=created_at, origination_seq=origination_seq, origination_boot=_PROCESS_BOOT_ID,
        raw_payload=raw, delivery_payload=delivery, attempts={},
    ))


def record_channel_attempt(channel, *, status, reason_code, error_type=None):
    frame = _ATTEMPT.get()
    if frame is not None:
        frame["attempts"][channel] = dict(status=status, reason_code=reason_code, error_type=error_type)


def take_attempt():
    frame = _ATTEMPT.get()
    _ATTEMPT.set(None)
    return frame


@contextmanager
def retry_attempt():
    attempt = dict(attempts={})
    token = _ATTEMPT.set(attempt)
    snapshot_token = _SNAPSHOT.set(None)
    try:
        yield attempt["attempts"]
    finally:
        _ATTEMPT.reset(token)
        _SNAPSHOT.reset(snapshot_token)


def _strict_privacy_level(goals):
    """Return None for invalid evidence, never a permissive fallback."""
    if goals is None:
        return "full"
    if not isinstance(goals, Mapping):
        return None
    levels = set()
    for key in _PRIVACY_KEYS:
        raw = goals.get(key)
        if raw is None or raw == "":
            continue
        if not isinstance(raw, str):
            return None
        # A truthy whitespace-only primary key masks the alias in the renderer.
        level = raw.strip().lower() or "full"
        if level not in _PRIVACY_LEVELS:
            return None
        levels.add(level)
    if len(levels) > 1:
        return None
    return next(iter(levels), "full")


def _receipt_privacy_level(event):
    """Use what the payload would render, including for v1 events without a stamp."""
    payload = event.get("delivery_payload")
    if "privacy_error" in event or not isinstance(payload, Mapping):
        return None
    level = _strict_privacy_level(payload)
    route = payload.get("route_info")
    for scope in (event, payload.get("notification_goals"),
                  route.get("notification_goals") if isinstance(route, Mapping) else None):
        if scope is None:
            continue
        if not isinstance(scope, Mapping):
            return None
        if any(key in scope for key in _PRIVACY_KEYS) and _strict_privacy_level(scope) != level:
            return None
    return level


def compensation_privacy_termination(event, goals):
    """Return the original rendering level or a terminal patch with no raw input."""
    original = _receipt_privacy_level(event)
    current = _strict_privacy_level(goals)
    if original is None or current is None:
        return dict(compensation_state="cancelled", reason_code="cancelled_privacy_invalid",
                    privacy_error="event_invalid" if original is None else "current_invalid",
                    event_privacy_level=original, current_privacy_level=current)
    if _PRIVACY_LEVELS.index(current) > _PRIVACY_LEVELS.index(original):
        return dict(compensation_state="cancelled", reason_code="cancelled_privacy_tightened",
                    event_privacy_level=original, current_privacy_level=current)
    return original


_NON_VERSION_TOP_KEYS = frozenset({
    "id", "subscription_id", "_index", "index", "owner_id", "name", "status", "enabled", "paused",
    "notification_goals", "goals", "created_at", "updated_at", "last_attempt", "last_failure",
    "last_decision", "defaults_applied",
})
_VERSION_SECTION_KEYS = (
    "basic", "constraints", "hard_constraints", "preferences", "soft_preferences", "advanced_rules",
)
INVALID_DELIVERY_VERSION = object()


def _strip_non_version_fields(sub):
    data = deepcopy({k: v for k, v in sub.items() if k not in _NON_VERSION_TOP_KEYS})
    for key in _VERSION_SECTION_KEYS:
        section = data.get(key)
        if section is None:
            continue
        if not isinstance(section, Mapping):
            raise TypeError("Invalid subscription section")
        data[key] = section = dict(section)
        for field in ("defaults_applied", "created_at", "updated_at", "notification_goals", "goals"):
            section.pop(field, None)
        if key == "advanced_rules":
            section.pop("alerts", None)
    return data


def subscription_delivery_version(sub, *, normalizer=None):
    """None is reserved for absent context or notification-only records, never invalid input."""
    if sub is None:
        return None
    try:
        if not isinstance(sub, Mapping) or sub.get("validation_status") == "invalid" or sub.get("invalid_reason"):
            return INVALID_DELIVERY_VERSION
        data = _strip_non_version_fields(sub)
        if all(key in _VERSION_SECTION_KEYS and not value for key, value in data.items()):
            return None
        if normalizer is None:
            # Avoid a module cycle and reuse the same migration rules as the CLI.
            from main import _normalize_subscription as normalizer

        # A second pass materializes defaults inferred from legacy fields on the first.
        for _ in range(2):
            normalized = normalizer(data, quiet=True)
            if (normalized.get("validation_status") == "invalid" or normalized.get("invalid_reason")
                    or str(normalized.get("lcc_policy") or "any").strip() not in LCC_POLICIES):
                return INVALID_DELIVERY_VERSION
            data = _strip_non_version_fields(normalized)
        canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    except Exception:
        # A malformed record must neither abort the batch nor authorize a legacy retry.
        return INVALID_DELIVERY_VERSION


def is_valid_delivery_version(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def invalidate_delivery_version(event):
    # Keep a non-sensitive marker so sibling channels cannot take the legacy path.
    event.pop("delivery_version", None)
    if event.get("delivery_version_error") != "invalid_at_creation":
        event["delivery_version_error"] = "invalid_stamp"


def compensation_version_termination(event, current_version, *, current_has_version_fields=True):
    if "delivery_version" not in event and "delivery_version_error" not in event:
        return None
    recorded = event.get("delivery_version")
    current = current_version if current_has_version_fields and is_valid_delivery_version(current_version) else None
    invalid = dict(compensation_state="cancelled", reason_code="cancelled_subscription_version_invalid")
    if "delivery_version_error" in event or not is_valid_delivery_version(recorded):
        return dict(invalid, version_error="event_invalid",
                    event_delivery_version=None, current_delivery_version=current)
    if current is None:
        return dict(invalid, version_error="current_invalid",
                    event_delivery_version=recorded, current_delivery_version=None)
    if current != recorded:
        return dict(compensation_state="cancelled", reason_code="cancelled_subscription_version_changed",
                    event_delivery_version=recorded, current_delivery_version=current)
    return None


def new_event(frame, *, subscription_id, subscription_label, route, method, recipient_email,
              pushplus_title, email_sent, pushplus_sent, aborted, error_channel, notification_goals=None,
              delivery_version=None):
    selected = {"email": {"email"}, "both": set(CHANNELS), "page_only": set()}.get(method, {"pushplus"})
    if not selected or not frame:
        return None
    fingerprints = {
        "email": email_recipient_fingerprint(recipient_email),
        "pushplus": pushplus_recipient_fingerprint(notification_goals),
    }
    channels = {}
    for channel, sent in zip(CHANNELS, (email_sent, pushplus_sent), strict=True):
        attempted = frame["attempts"].get(channel, {})
        if channel not in selected:
            status, compensation = "not_selected", "none"
        elif sent is True:
            status, compensation = "accepted", "none"
        elif sent is None:
            status, compensation = "not_attempted", "pending"
        elif attempted.get("status") == "timeout_unknown" or (
            not attempted and channel == error_channel and aborted in UNKNOWN_ERRORS
        ):
            status, compensation = "timeout_unknown", "manual_review_blocked"
        else:
            status, compensation = "rejected", "pending"
        channels[channel] = dict(
            status=status, compensation_state=compensation, compensation_attempts=0,
            recipient_fingerprint=fingerprints[channel],
            reason_code=attempted.get("reason_code", status),
            error_type=attempted.get("error_type") or (aborted if channel == error_channel else None),
        )
    now = timestamp()
    event = dict(
        event_id=uuid4().hex, created_at=frame.get("created_at", now), updated_at=now,
        subscription_id=subscription_id,
        **{key: frame[key] for key in ("origination_seq", "origination_boot") if key in frame},
        subscription_label=subscription_label, route=route, method=method,
        quote_observed_at=_quote_observed_at(frame),
        pushplus_title=pushplus_title, snapshot_persisted=False,
        delivery_payload=strip_detail_token_from_payload(frame["delivery_payload"]), channels=channels,
    )
    if is_valid_delivery_version(delivery_version):
        event["delivery_version"] = delivery_version
    elif delivery_version is not None:
        event["delivery_version_error"] = "invalid_at_creation"
    level = _receipt_privacy_level(event)
    if level is None or (notification_goals is not None and _strict_privacy_level(notification_goals) != level):
        event["privacy_error"] = "invalid_at_creation"
    else:
        event["privacy_level"] = level
    return event


def read_ledger(path):
    if not Path(path).exists():
        return dict(schema_version=SCHEMA, events=[], baselines={})
    try:
        ledger = read_json(path)
    except (JsonStoreReadError, *JSON_READ_ERRORS) as exc:
        raise ValueError("Delivery receipt ledger unreadable") from exc
    if not isinstance(ledger, dict) or ledger.get("schema_version") != SCHEMA or not isinstance(ledger.get("events"), list):
        raise ValueError("Unexpected delivery receipt ledger schema")
    baselines = ledger.setdefault("baselines", {})
    if not isinstance(baselines, dict) or not all(isinstance(row, dict) for row in baselines.values()):
        raise ValueError("Unexpected delivery receipt ledger schema")
    if "capacity_status" in ledger:
        cap = ledger["capacity_status"]
        if (not isinstance(cap, dict) or cap.get("state") not in ("normal", "active_overflow")
                or type(cap.get("overflow")) is not bool
                or any(type(cap.get(k)) is not int or cap[k] < 0 for k in _CAPACITY_COUNTS)):
            raise ValueError("Unexpected delivery receipt ledger schema")
    return ledger


def baseline_scope_key(event):
    if not isinstance(event, Mapping):
        return None
    sub_id = str(event.get("subscription_id") or "").strip() or f"route:{event.get('route', '')}"
    payload = event.get("delivery_payload")
    returning = isinstance(payload, Mapping) and payload.get("processing_phase") == "return_only"
    return f"{sub_id}::{'return_only' if returning else 'default'}"


def is_strictly_newer(cand, base, *, events=()):
    """Send initiation outranks receipt order. Local counters only compare within one boot."""
    if not all(isinstance(row, Mapping) and _nonblank(row.get("event_id")) for row in (cand, base)):
        return False
    if cand.get("event_id") == base.get("event_id"):
        return False
    a, b = _utc_time(cand.get("created_at")), _utc_time(base.get("created_at"))
    if a is not None and b is not None and a != b:
        return a > b
    if cand.get("origination_boot") and cand["origination_boot"] == base.get("origination_boot"):
        a, b = cand.get("origination_seq"), base.get("origination_seq")
        if type(a) is int and type(b) is int and a != b:
            return a > b
    a, b = cand.get("event_seq"), base.get("event_seq")
    if type(a) is int or type(b) is int:
        return type(a) is int and type(b) is int and a > b
    issues = receipt_issues(events)
    positions = {e["event_id"]: i for i, e in enumerate(events) if i not in issues}
    return positions.get(cand.get("event_id"), -1) > positions.get(base.get("event_id"), len(events))


def evaluate_baseline_guard(ledger, event, *, now_iso=None):
    events = ledger.get("events", [])
    issues = receipt_issues(events)
    if inspect_receipt_event(event) or any(
            isinstance(events[i], dict) and events[i].get("event_id") == event["event_id"] for i in issues):
        return dict(allowed=False, scope=None, winning_baseline=None,
                    audit=dict(outcome="invalid_receipt", checked_at=now_iso or timestamp()))
    scope = baseline_scope_key(event)
    watermark = ledger.get("baselines", {}).get(scope)
    references = [watermark] if watermark is not None else []
    references.extend(e for i, e in enumerate(events) if i not in issues
                      and e.get("snapshot_persisted") is True and baseline_scope_key(e) == scope)
    winner = None
    for base in references:
        if not is_strictly_newer(event, base, events=events):
            if winner is None or is_strictly_newer(base, winner, events=events):
                winner = base
    result = dict(allowed=winner is None, scope=scope, winning_baseline=winner)
    if winner is not None:
        result["audit"] = dict(
            outcome="skipped_stale_generation", scope=scope, checked_at=now_iso or timestamp(),
            preserved_event_id=winner.get("event_id"), preserved_event_seq=winner.get("event_seq"),
            preserved_created_at=winner.get("created_at"),
        )
    return result


def _trim_baselines(ledger):
    baselines = ledger["baselines"]
    if len(baselines) <= MAX_STORED_BASELINES:
        return
    events = ledger.get("events", [])
    issues = receipt_issues(events)
    active = {baseline_scope_key(e) for i, e in enumerate(events) if i not in issues}
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    inactive = sorted(
        (scope for scope in baselines if scope not in active),
        key=lambda scope: _utc_time(baselines[scope].get("persisted_at")) or oldest,
    )
    for scope in inactive[:len(baselines) - MAX_STORED_BASELINES]:
        del baselines[scope]


def _watermark(event, stamp):
    return dict(
        event_id=event["event_id"], event_seq=event.get("event_seq"), created_at=event.get("created_at"),
        quote_observed_at=event.get("quote_observed_at"), origination_boot=event.get("origination_boot"),
        origination_seq=event.get("origination_seq"), persisted_at=stamp,
    )


def record_baseline_persisted(ledger, event, *, now_iso=None):
    scope = baseline_scope_key(event)
    stamp = now_iso or timestamp()
    event.update(snapshot_persisted=True, updated_at=stamp,
                 baseline_guard=dict(outcome="advanced", scope=scope, advanced_at=stamp))
    ledger.setdefault("baselines", {})[scope] = _watermark(event, stamp)
    _trim_baselines(ledger)


def is_manual_review_blocked(state):
    # A manual cancellation settles the channel without rewriting transport history.
    if not isinstance(state, Mapping):
        return False
    compensation = state.get("compensation_state")
    return compensation == "manual_review_blocked" or (
        state.get("status") == "timeout_unknown" and (
            not isinstance(compensation, str) or compensation not in SETTLED_COMPENSATION_STATES
        )
    )


def is_active_event(event) -> bool:
    if inspect_receipt_event(event):
        return has_blocked_channel(event)
    return any(ch["compensation_state"] in ACTIVE_COMPENSATION_STATES or is_manual_review_blocked(ch)
               for ch in event["channels"].values())


def _retained_indices(events):
    chosen = {i for i, event in enumerate(events) if is_active_event(event)}
    for i in reversed(range(len(events))):
        if len(chosen) >= MAX_STORED_EVENTS:
            break
        chosen.add(i)
    return chosen


def _trim(events):
    source = _isolated_events(events)
    chosen = _retained_indices(source)
    return [event for i, event in enumerate(source) if i in chosen]


def write_ledger(path, ledger):
    if isinstance(ledger, dict) and isinstance(ledger.get("events"), list):
        ledger = dict(ledger, events=_isolated_events(ledger["events"]))
    clean, _ = replace_lone_surrogates(ledger)
    check_json_nesting(clean)
    write_text_atomic(path, json.dumps(clean, ensure_ascii=False, indent=2, default=str))


def _append_event(ledger, event):
    events = ledger["events"]
    baselines = ledger["baselines"]
    issues = receipt_issues(events)
    rows = itertools.chain((e for i, e in enumerate(events) if i not in issues), baselines.values())
    latest = max((e["event_seq"] for e in rows if type(e.get("event_seq")) is int), default=0)
    if inspect_receipt_event(event) is None:
        event["event_seq"] = max(latest, len(events)) + 1
    rebalance_ledger(ledger, candidates=[*events, event])


def rebalance_ledger(ledger, *, candidates=None, now_iso=None) -> dict:
    prev_cap = ledger.get("capacity_status") if isinstance(ledger.get("capacity_status"), Mapping) else {}
    prev_overflow = prev_cap.get("overflow") is True
    prev_active = prev_cap.get("active_count", 0)
    source = _isolated_events(ledger["events"] if candidates is None else candidates)
    baselines = ledger.setdefault("baselines", {})
    kept = _retained_indices(source)
    retained = [e for i, e in enumerate(source) if i in kept]
    if len(retained) < len(source):
        # A legacy v1 receipt may be the only copy of a generation about to rotate out.
        for i, old in enumerate(source):
            if i not in kept and inspect_receipt_event(old) is None and old.get("snapshot_persisted") is True:
                scope = baseline_scope_key(old)
                if scope not in baselines or is_strictly_newer(old, baselines[scope], events=source):
                    baselines[scope] = _watermark(old, old.get("updated_at") or old.get("created_at"))
    ledger["events"] = retained
    _trim_baselines(ledger)
    active_count = sum(map(is_active_event, retained))
    overflow = active_count > MAX_STORED_EVENTS
    cap = ledger["capacity_status"] = dict(
        state="active_overflow" if overflow else "normal", overflow=overflow,
        active_count=active_count,
        pending_count=sum(any(ch.get("compensation_state") == "pending" for ch in e["channels"].values())
                          for e in retained if inspect_receipt_event(e) is None),
        blocked_count=sum(map(has_blocked_channel, retained)),
        settled_count=len(retained) - active_count, stored_count=len(retained),
        overflow_count=max(0, active_count - MAX_STORED_EVENTS), max_stored_events=MAX_STORED_EVENTS,
        updated_at=now_iso or timestamp(),
    )
    if overflow and (not prev_overflow or active_count > prev_active):
        safe_log_json("[渠道回执][容量告警] ", dict(cap, retained_all_active=True))
    return cap


def store_event(event, path=None, *, namespace=None):
    if path is None:
        with _MEMORY_LOCK:
            ledger = _MEMORY_LEDGERS.setdefault(namespace, {"events": [], "baselines": {}})
            _append_event(ledger, event)
            _RECENT[:] = _trim([*_RECENT, event])
    else:
        with file_lock(path):
            ledger = read_ledger(path)
            _append_event(ledger, event)
            write_ledger(path, ledger)
    if (inspect_receipt_event(event) is None
            and any(ch["status"] == "accepted" for ch in event["channels"].values())):
        _SNAPSHOT.set(dict(event=event, path=path, namespace=namespace))


def receipt_index(events, event_id):
    if not _nonblank(event_id):
        return None
    matches = [i for i, e in enumerate(events) if isinstance(e, dict) and e.get("event_id") == event_id]
    if len(matches) == 1 and inspect_receipt_event(events[matches[0]]) is None:
        return matches[0]
    return None


def _find_event(ledger, event_id):
    index = receipt_index(ledger["events"], event_id)
    return ledger["events"][index] if index is not None else None


def claim_channel_attempt(ledger, *, event_id, channel, now_iso=None) -> str:
    """Reserve one attempt under the caller's ledger lock before dispatch."""
    event = _find_event(ledger, event_id)
    if event is None:
        raise KeyError(event_id)
    state = event["channels"][channel]
    attempts = int(state["compensation_attempts"])
    if (state["compensation_state"] != "pending" or state["status"] not in {"rejected", "not_attempted"}
            or attempts >= MAX_COMPENSATION_ATTEMPTS):
        raise ValueError("Channel is not eligible for compensation")
    attempt_id = uuid4().hex
    stamp = now_iso or timestamp()
    state.update(status="timeout_unknown", compensation_state="manual_review_blocked",
                 compensation_attempts=attempts + 1, reason_code="compensation_in_progress",
                 error_type=None, claim_attempt_id=attempt_id, claimed_at=stamp)
    event["updated_at"] = stamp
    rebalance_ledger(ledger, now_iso=stamp)
    return attempt_id


def abort_unstarted_claim(ledger, *, event_id, channel, attempt_id, previous, terminal, now_iso):
    """Undo only our unsent reservation in the freshly locked ledger."""
    event = _find_event(ledger, event_id)
    state = event["channels"].get(channel) if event is not None else None
    if (not state or not attempt_id or state.get("claim_attempt_id") != attempt_id
            or state.get("compensation_state") != "manual_review_blocked"
            or state.get("reason_code") != "compensation_in_progress"):
        return dict(committed=False, summary_key="claim_conflicts")
    for key in ("status", "compensation_attempts", "error_type"):
        if key in previous:
            state[key] = previous[key]
        else:
            state.pop(key, None)
    state.pop("claim_attempt_id", None)
    state.pop("claimed_at", None)
    state.update(terminal, terminated_at=now_iso)
    event["updated_at"] = now_iso
    rebalance_ledger(ledger, now_iso=now_iso)
    return dict(committed=True, summary_key=state["compensation_state"])


def commit_channel_attempt(ledger, *, event_id, channel, attempt_id, status, reason_code,
                           error_type=None, now_iso=None) -> dict:
    """Apply an outcome only to the same live claim in a freshly read ledger."""
    event = _find_event(ledger, event_id)
    state = event["channels"].get(channel) if event is not None else None
    if (not state or state.get("compensation_state") != "manual_review_blocked"
            or not attempt_id or state.get("claim_attempt_id") != attempt_id):
        return dict(committed=False, summary_key="claim_conflicts", event=event)
    if status == "accepted":
        compensation, key = "compensated", "compensated"
    elif status == "timeout_unknown":
        compensation, key = "manual_review_blocked", "blocked"
    elif state["compensation_attempts"] >= MAX_COMPENSATION_ATTEMPTS:
        compensation, key = "exhausted", "exhausted"
    else:
        compensation, key = "pending", "still_pending"
    state.update(status=status, compensation_state=compensation, reason_code=reason_code,
                 error_type=error_type, last_attempt_id=attempt_id)
    if compensation != "manual_review_blocked":
        state.pop("claim_attempt_id", None)
        state.pop("claimed_at", None)
    event["updated_at"] = now_iso or timestamp()
    return dict(committed=True, summary_key=key, compensation_state=compensation, event=event)


def list_manual_review_claims(path) -> list[dict]:
    if path is None or not Path(path).exists():
        return []
    event_fields = ("event_id", "event_seq", "subscription_id", "subscription_label", "route",
                    "created_at", "updated_at", "quote_observed_at", "snapshot_persisted")
    channel_fields = ("status", "compensation_state", "compensation_attempts", "reason_code",
                      "error_type", "claim_attempt_id", "claimed_at")
    claims = []
    with file_lock(path):
        for event in _isolated_events(read_ledger(path)["events"]):
            for channel, state in event["channels"].items():
                if not is_manual_review_blocked(state):
                    continue
                row = {k: event.get(k) for k in event_fields}
                row.update({k: state.get(k) for k in channel_fields})
                row["channel"] = channel
                claims.append({k: redact_text(v) if isinstance(v, str) else v for k, v in row.items()})
    return claims


def resolve_manual_review_claim(path, *, event_id, channel, resolution, operator_note=None,
                                expected_attempt_id=None, now_iso=None) -> dict:
    if channel not in CHANNELS or resolution not in ("confirm_delivered", "cancel", "requeue_pending"):
        raise ValueError("Invalid channel or manual resolution")
    if path is None or not Path(path).exists():
        raise FileNotFoundError(path)
    with file_lock(path):
        ledger = read_ledger(path)
        event = _find_event(ledger, event_id)
        if event is None:
            raise KeyError(event_id)
        state = event["channels"][channel]
        if not is_manual_review_blocked(state):
            raise ValueError("Channel is not blocked for manual review")
        previous_id = state.get("claim_attempt_id")
        if expected_attempt_id is not None and previous_id != expected_attempt_id:
            raise ValueError("Claim attempt_id mismatch")
        stamp = now_iso or timestamp()
        if resolution == "confirm_delivered":
            state.update(status="accepted", compensation_state="compensated",
                         reason_code="manual_review_confirmed_delivered", error_type=None)
        elif resolution == "cancel":
            state.update(compensation_state="cancelled", reason_code="manual_review_cancelled", terminated_at=stamp)
        else:
            state.update(status="rejected", compensation_state="pending", reason_code="manual_review_requeued",
                         error_type=None, compensation_attempts=min(int(state.get("compensation_attempts", 0)),
                                                                    MAX_COMPENSATION_ATTEMPTS - 1))
        state.pop("claim_attempt_id", None)
        state.pop("claimed_at", None)
        state["manual_resolution"] = dict(resolution=resolution, resolved_at=stamp, previous_attempt_id=previous_id,
                                          note=redact_text(operator_note) if operator_note else None)
        event["updated_at"] = stamp
        rebalance_ledger(ledger, now_iso=stamp)
        write_ledger(path, ledger)
        return deepcopy(state)


@contextmanager
def snapshot_transaction():
    """Serialize only the local comparison/write/mark sequence, never the initial send."""
    pending = _SNAPSHOT.get()
    if pending is None or "ledger" in pending:
        yield pending
        return
    path = pending["path"]
    with _MEMORY_LOCK if path is None else file_lock(path):
        ledger = _MEMORY_LEDGERS[pending["namespace"]] if path is None else read_ledger(path)
        event = pending["event"]
        # A full queue of active claims can evict even a just-accepted receipt.
        item = _find_event(ledger, event.get("event_id")) if isinstance(event, dict) else None
        if item is None:
            item = event
        active = dict(pending, ledger=ledger, event=item, original=event)
        _SNAPSHOT.set(active)
        try:
            yield active
        finally:
            if _SNAPSHOT.get() is active:
                _SNAPSHOT.set(pending)


def _check_snapshot(namespace, *, advance):
    with snapshot_transaction() as pending:
        if pending is None:
            return True
        if pending["namespace"] is not None and pending["namespace"] != namespace:
            _SNAPSHOT.set(None)
            return False
        ledger, event = pending["ledger"], pending["event"]
        guard = evaluate_baseline_guard(ledger, event)
        if guard["allowed"] and not advance:
            return True
        _SNAPSHOT.set(None)
        if guard.get("audit", {}).get("outcome") == "invalid_receipt":
            return False
        # Stage the ledger and its event together so the staged row keeps its identity.
        target, row = (ledger, event) if pending["path"] is None else deepcopy((ledger, event))
        if guard["allowed"]:
            record_baseline_persisted(target, row)
        else:
            row.update(baseline_guard=guard["audit"], updated_at=guard["audit"]["checked_at"])
        if pending["path"] is not None:
            write_ledger(pending["path"], target)
            event.update(row)
            pending["original"].update(row)
            ledger["baselines"] = target["baselines"]
        return guard["allowed"]


def precheck_snapshot_baseline(*, namespace):
    return _check_snapshot(namespace, advance=False)


def mark_snapshot(success, *, namespace=None):
    if not success:
        _SNAPSHOT.set(None)
        return
    _check_snapshot(namespace, advance=True)
