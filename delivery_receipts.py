"""Bounded local delivery receipts; independent of notification transports."""
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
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
MAX_COMPENSATION_ATTEMPTS = 3
DEFAULT_EVENT_TTL_SECONDS = 12 * 3600
CHANNELS = ("email", "pushplus")
UNKNOWN_ERRORS = {
    "TimeoutError", "ReadTimeout", "WriteTimeout", "PoolTimeout", "RemoteProtocolError",
    "SMTPServerDisconnected", "EOFError", "ConnectionResetError", "BrokenPipeError",
}
_ATTEMPT = ContextVar("delivery_attempt", default=None)
_SNAPSHOT = ContextVar("delivery_snapshot_receipt", default=None)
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
    _SNAPSHOT.set(None)
    _ATTEMPT.set(dict(raw_payload=deepcopy(raw_payload), delivery_payload=deepcopy(delivery_payload), attempts={}))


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
        event_id=uuid4().hex, created_at=now, updated_at=now, subscription_id=subscription_id,
        subscription_label=subscription_label, route=route, method=method,
        quote_observed_at=_quote_observed_at(frame),
        pushplus_title=pushplus_title, snapshot_persisted=False,
        delivery_payload=frame["delivery_payload"], channels=channels,
    )


def read_ledger(path):
    if not Path(path).exists():
        return dict(schema_version=SCHEMA, events=[])
    try:
        ledger = read_json(path)
    except (JsonStoreReadError, *JSON_READ_ERRORS) as exc:
        raise ValueError("Delivery receipt ledger unreadable") from exc
    if not isinstance(ledger, dict) or ledger.get("schema_version") != SCHEMA or not isinstance(ledger.get("events"), list):
        raise ValueError("Unexpected delivery receipt ledger schema")
    return ledger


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


def _append_event(events, event):
    latest = max((e["event_seq"] for e in events if type(e.get("event_seq")) is int), default=0)
    event["event_seq"] = max(latest, len(events)) + 1
    return _trim([*events, event])


def store_event(event, path):
    if path is None:
        _RECENT[:] = _append_event(_RECENT, event)
    else:
        with file_lock(path):
            ledger = read_ledger(path)
            ledger["events"] = _append_event(ledger["events"], event)
            write_ledger(path, ledger)
    if any(ch["status"] == "accepted" for ch in event["channels"].values()):
        _SNAPSHOT.set((event, path))


def mark_snapshot(success):
    pending = _SNAPSHOT.get()
    _SNAPSHOT.set(None)
    if pending is None or not success:
        return
    event, path = pending
    if path is None:
        event.update(snapshot_persisted=True, updated_at=timestamp())
        return
    with file_lock(path):
        ledger = read_ledger(Path(path))
        for item in ledger["events"]:
            if item["event_id"] == event["event_id"]:
                item.update(snapshot_persisted=True, updated_at=timestamp())
                write_ledger(path, ledger)
                return
