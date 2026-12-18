"""Bounded local delivery receipts; independent of notification transports."""
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import itertools
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4

from atomic_json_store import (
    JSON_READ_ERRORS,
    JsonStoreReadError,
    check_json_nesting,
    read_json,
    replace_lone_surrogates,
    write_text_atomic,
)
from local_file_lock import file_lock


SCHEMA = "delivery_receipts_v1"
MAX_STORED_EVENTS = 200
MAX_STORED_BASELINES = 500
MAX_COMPENSATION_ATTEMPTS = 3
DEFAULT_EVENT_TTL_SECONDS = 12 * 3600
CHANNELS = ("email", "pushplus")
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


def newer_event(events, index):
    """Prefer append sequence. Legacy receipts are ordered by UTC instant, then position."""
    newest = index
    for pos, other in enumerate(events):
        if pos == index or other["subscription_id"] != events[index]["subscription_id"]:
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


def begin_attempt(raw_payload, delivery_payload):
    created_at = timestamp()
    origination_seq = next(_ORIGINATION_COUNTER)
    _SNAPSHOT.set(None)
    _ATTEMPT.set(dict(
        created_at=created_at, origination_seq=origination_seq, origination_boot=_PROCESS_BOOT_ID,
        raw_payload=deepcopy(raw_payload), delivery_payload=deepcopy(delivery_payload), attempts={},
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


def new_event(frame, *, subscription_id, subscription_label, route, method, recipient_email,
              pushplus_title, email_sent, pushplus_sent, aborted, error_channel, notification_goals=None):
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
    return dict(
        event_id=uuid4().hex, created_at=frame.get("created_at", now), updated_at=now,
        subscription_id=subscription_id,
        **{key: frame[key] for key in ("origination_seq", "origination_boot") if key in frame},
        subscription_label=subscription_label, route=route, method=method,
        quote_observed_at=_quote_observed_at(frame),
        pushplus_title=pushplus_title, snapshot_persisted=False,
        delivery_payload=frame["delivery_payload"], channels=channels,
    )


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
    return ledger


def baseline_scope_key(event):
    sub_id = str(event.get("subscription_id") or "").strip() or f"route:{event.get('route', '')}"
    payload = event.get("delivery_payload")
    returning = isinstance(payload, Mapping) and payload.get("processing_phase") == "return_only"
    return f"{sub_id}::{'return_only' if returning else 'default'}"


def is_strictly_newer(cand, base, *, events=()):
    """Send initiation outranks receipt order. Local counters only compare within one boot."""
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
    positions = {e.get("event_id"): i for i, e in enumerate(events)}
    return positions.get(cand.get("event_id"), -1) > positions.get(base.get("event_id"), len(events))


def evaluate_baseline_guard(ledger, event, *, now_iso=None):
    scope = baseline_scope_key(event)
    events = ledger.get("events", [])
    watermark = ledger.get("baselines", {}).get(scope)
    references = [watermark] if watermark is not None else []
    references.extend(e for e in events if e.get("snapshot_persisted") is True and baseline_scope_key(e) == scope)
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
    active = {baseline_scope_key(e) for e in ledger.get("events", [])}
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


def _trim(events):
    active = [
        e for e in events if any(c["compensation_state"] in {"pending", "manual_review_blocked"}
                                 for c in e["channels"].values())
    ][-MAX_STORED_EVENTS:]
    chosen = {e["event_id"] for e in active}
    for e in reversed(events):
        if len(chosen) == MAX_STORED_EVENTS:
            break
        chosen.add(e["event_id"])
    return [e for e in events if e["event_id"] in chosen]


def write_ledger(path, ledger):
    clean, _ = replace_lone_surrogates(ledger)
    check_json_nesting(clean)
    write_text_atomic(path, json.dumps(clean, ensure_ascii=False, indent=2, default=str))


def _append_event(ledger, event):
    events = ledger["events"]
    baselines = ledger["baselines"]
    rows = itertools.chain(events, baselines.values())
    latest = max((e["event_seq"] for e in rows if type(e.get("event_seq")) is int), default=0)
    event["event_seq"] = max(latest, len(events)) + 1
    retained = _trim([*events, event])
    if len(retained) <= len(events):
        # A legacy v1 receipt may be the only copy of a generation about to rotate out.
        kept = {e["event_id"] for e in retained}
        for old in events:
            if old["event_id"] not in kept and old.get("snapshot_persisted") is True:
                scope = baseline_scope_key(old)
                if scope not in baselines or is_strictly_newer(old, baselines[scope], events=events):
                    baselines[scope] = _watermark(old, old.get("updated_at") or old.get("created_at"))
    ledger["events"] = retained
    _trim_baselines(ledger)


def store_event(event, path, *, namespace=None):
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
    if any(ch["status"] == "accepted" for ch in event["channels"].values()):
        _SNAPSHOT.set(dict(event=event, path=path, namespace=namespace))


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
        item = next((e for e in ledger["events"] if e["event_id"] == event["event_id"]), event)
        active = dict(pending, ledger=ledger, event=item)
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
        if guard["allowed"]:
            record_baseline_persisted(ledger, event)
        else:
            event.update(baseline_guard=guard["audit"], updated_at=guard["audit"]["checked_at"])
        if pending["path"] is not None:
            write_ledger(pending["path"], ledger)
        return guard["allowed"]


def precheck_snapshot_baseline(*, namespace):
    return _check_snapshot(namespace, advance=False)


def mark_snapshot(success, *, namespace=None):
    if not success:
        _SNAPSHOT.set(None)
        return
    _check_snapshot(namespace, advance=True)
