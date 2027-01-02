"""Receipt truth, transport fault isolation and containment of malformed siblings."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from contextvars import copy_context
import errno
import hashlib
import io
import json
import logging
import os
from pathlib import Path
from smtplib import SMTPServerDisconnected
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import api_usage
import config_loader
import constraint_fingerprint
import delivery_receipts as dr
import form_structure
import main
import notifier
import plan_tracker
import runtime_backup
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
ROUTE = "PVG-KIX"
CANARY = "canary-token@example.invalid"
PROTECTED = {
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "web_form.py": (134272, "a283c2391841d8f6a4fc4593d8212d69509db3f67d55bd89dd29183575d6fc1a"),
    "subscription_repository.py": (13893, "504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "notification_config.py": (1941, "df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452"),
    "detail_access.py": (2111, "bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01"),
    "pushplus_sections.py": (7095, "abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "analyzer.py": (585242, "b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae"),
    "form_structure.py": (56407, "44b4c0292e18cd93dbc7b6d1b5a00cf203649ecf3df42366d5f0a682ce405611"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "form_concepts.py": (37206, "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "cabin_allocation.py": (7001, "4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "mixed_cabin.py": (12079, "cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2"),
    "price_estimator.py": (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
    "collection_plan.py": (40824, "8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e"),
    "request_cache.py": (57721, "fe288a274ffab1200beff4bd886fa050ff5a90b5ec4b14ab79e52edb822e4195"),
    "price_calendar.py": (32579, "ed826b625b120144faae40c360e883ab6ae09037025a87ed8551ca8124161c00"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
}
ENDINGS = {
    "main.py": 1, "delivery_receipts.py": 1, "constraint_fingerprint.py": 1,
    "notifier.py": 18, "analyzer.py": 7, "web_form.py": 1, "subscription_repository.py": 1,
    "detail_access.py": 1, "runtime_backup.py": 1, "price_calendar.py": 1,
}
LOCKS = {
    "notifier.py": {
        "build_notification_payload": "5db09e4d9d42c04def2766c544eb02f5fed5e24b2cfe0486a34b0c5d3ff14714",
        "render_email": "1dda41baa9b20b21fd14b3e703cafcd3b4e1cdbeb0150d617d7024f8ab217955",
        "render_detail_html": "cefe927d905e3f0cbe32c7f032dc2f81aa988e84a241eac70587175d86a539f6",
        "render_pushplus_sections": "75f4f4f448dc777f9e763dc8da6f638fd3da24d7cbe64db15791e4ec97b314a6",
        "_collected_datetime": "8235991c9e49725d09316ead36531767b153e03bb0bb5bf0d443a1cfb1de4f32",
        "_collected_time_text": "f1878902bc91e7db22f147ec1eed56f5d1a1da20df0a49103d590b7ebd20c5e4",
        "_flight_price_text": "50fe13b9098b059e1fb9be1339db5960cd7167cfc74a827142a48bfe7676f6d8",
        "_message_collected_time": "893f2892334b4dce92dec5b1ad7470be5b5ba2d90c2136b271c25d221f90b0f9",
        "_flight_is_daytime_enough": "eabd426ba8b0f0641d069d76d13cb28711cd8a118d64edf369914a95a8db54e6",
        "_action_zone_label": "77c25445153ddf08491f8faaa891be65d79290eaeaa78a010ad056bb35ae53a8",
        "_payload_action_range": "2f7bd55acac47b4d307d40fe8321bd666ae3d5d31a63bb6a54a0e61e3c5d4dc4",
        "_round_trip_combo_tags": "65520009a2ed49aea80a7d53d40861f1611a98546ae0581e7fb60805bdfccf63",
    },
    "main.py": {
        "_notification_tcurve": "fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a",
        "_notification_forecast": "c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f",
        "_notification_provenance_context": "0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba",
        "_process_scheduled_subscription": "62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7",
        "load_file_subscriptions": "0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390",
    },
    "web_form.py": {
        "build_subscription": "2ba7ea206f41d53c0d0d8686be8fcd3c9b81783b5a07bdcb01536af2bcf0e5be",
    },
    "atomic_json_store.py": {
        "update_json": "78f415d4292bf9b893aaaab9b76573ea32d9c45a5405cd200d452b7ba07e6b02",
    },
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fields(data):
    form = MultiDict()
    for key, value in data.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                form.add(key, "true" if item is True else str(item))
    return form


def examples():
    for name, case in read(FIXTURES / "form_normalization_baseline_v1.json")["scenarios"].items():
        for page in ("quick", "full"):
            form = fields(case["form_input"])
            form["form_page"] = page
            raw = web_form.build_subscription(form)
            normal = main.normalize_subscription(raw)
            edited = web_form.build_subscription(fields(form_structure.subscription_to_form_values(normal)))
            yield (name, page), raw, normal, edited, case["normalized_subscription"]


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(self.output))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        for target in ("socket.create_connection", "socket.socket.connect", "socket.socket.connect_ex",
                       "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError(target)))
        for name in ("Client", "AsyncClient"):
            client = getattr(main.httpx, name, None)
            if client is not None:
                self.enterContext(patch.object(client, "send", side_effect=AssertionError("httpx")))
        self.subs = root / "subscriptions.json"
        self.path = root / "delivery_receipts.json"
        for module, name, path in (
            (main, "DELIVERY_RECEIPTS_PATH", self.path), (main, "SUBSCRIPTIONS_PATH", self.subs),
            (web_form, "SUBSCRIPTIONS_PATH", self.subs), (web_form, "FEEDBACK_PATH", root / "feedback.json"),
            (web_form, "PAGE_PAYLOADS_DIR", root / "pages"), (config_loader, "RUNTIME_CONFIG_PATH", root / "empty.yaml"),
            (storage, "DB_PATH", root / "prices.db"), (plan_tracker, "DEFAULT_DATA_DIR", root / "pushed_plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", root / "feedback.json"),
            (api_usage, "DEFAULT_USAGE_PATH", root / "usage.json"),
        ):
            self.enterContext(patch.object(module, name, path))


def _capture(func, *args):
    try:
        return func(*args), None
    except Exception as exc:
        return None, exc


def subscription(sid, method="email"):
    return dict(id=sid, notification_goals=dict(method=method, email="recipient@example.invalid"))


def quote(sid, **changes):
    return dict(
        route=ROUTE, subscription_id=sid, current_price=1200,
        snapshot=dict(route=ROUTE, depart_date="2027-10-01", subscription_id=sid),
        recommended_plans=[dict(main_flight=dict(flight_no="MU501", price=1200))],
    ) | changes


def pending(sid, method="email", **changes):
    goals = subscription(sid, method)["notification_goals"]
    return dr.new_event(
        dict(delivery_payload=quote(sid, **changes), attempts={}),
        subscription_id=sid, subscription_label=sid, route=ROUTE, method=method,
        recipient_email=goals["email"], notification_goals=goals, pushplus_title="quote",
        email_sent=False, pushplus_sent=False, aborted=None, error_channel=None,
    )


NO_BASELINE = (dict(covered_empty=True), dict(source_degradation=dict(data_incomplete=True)),
               dict(source_degradation=dict(airport_coverage_incomplete=True)))


class ReceiptContracts(OfflineCase):
    def setUp(self):
        super().setUp()
        self.enterContext(dr.retry_attempt())
        self.hooks = {k: self.enterContext(patch.object(main, k, return_value=v)) for k, v in (
            ("render_email", ("subject", "html", {})), ("render_detail_html", "page"),
            ("render_pushplus_sections", "body"), ("_save_result_for_page", {}),
            ("feedback_acknowledgement", None), ("send_email", True), ("send", True),
        )}

    def seed(self, events, *subs):
        self.subs.write_text(json.dumps(subs), encoding="utf-8")
        # Simulate external damage, bypassing production write-time sanitisation.
        ledger = dict(schema_version=dr.SCHEMA, events=events, baselines={})
        self.path.write_text(json.dumps(ledger), encoding="utf-8")

    def deliver(self, payload, method="email"):
        sub = subscription(payload["subscription_id"], method)
        with patch.object(main, "build_notification_payload", return_value=payload):
            return main._deliver_notification(sub, ROUTE, {})

    def check_baselines(self, payload):
        keys = payload["snapshot"]
        last = storage.get_last_push_price(**keys)
        snap = storage.get_last_push_snapshot(**keys)
        plans = plan_tracker.load_pushed_plans(payload["subscription_id"], data_dir=plan_tracker.DEFAULT_DATA_DIR)
        record = plans.get("last_pushed", {}).get("plan_a", {})
        self.assertEqual(((last or {}).get("price"), (snap or {}).get("price"),
                          record.get("price"), record.get("flight_no")), (1200, 1200, 1200, "MU501"))

    def test_g01_initial_delivery_marks_snapshot_persisted_only_when_baselines_actually_write(self):
        valid = quote("complete")
        self.assertIs(notifier.persist_notification_payload(valid), True)
        self.check_baselines(valid)
        first = quote("initial")
        self.assertIs(self.deliver(first), True)
        ledger = read(self.path)
        event, = ledger["events"]
        self.assertIs(event["snapshot_persisted"], True)
        self.assertEqual(ledger["baselines"][dr.baseline_scope_key(event)]["event_id"], event["event_id"])
        self.check_baselines(first)

        no_keys = (dict(snapshot={"route": ROUTE}), dict(snapshot={"depart_date": "2027-10-01"}))
        invalid = [dict(current_price=p, recommended_plans=[])
                   for p in (0, -1, True, False, "invalid", float("inf"), float("nan"))]
        for i, args in enumerate((*NO_BASELINE, *no_keys, *invalid)):
            self.path.unlink()
            payload = quote(f"skip{i}", **args)
            with (patch.object(notifier, "save_last_push_price") as price,
                  patch.object(notifier, "save_push_snapshot") as snap):
                self.assertIs(notifier.persist_notification_payload(payload), False)
                price.assert_not_called()
                snap.assert_not_called()
            self.assertIs(self.deliver(payload), True)
            ledger = read(self.path)
            self.assertIs(ledger["events"][0]["snapshot_persisted"], False)
            self.assertEqual(ledger["baselines"], {})
        no_price = quote("no-price", current_price=None, recommended_plans=[])
        self.assertIs(notifier.persist_notification_payload(no_price), True)
        self.assertIsNotNone(storage.get_last_push_snapshot(**no_price["snapshot"]))
        self.assertIsNone(storage.get_last_push_price(**no_price["snapshot"]))
        self.assertIs(notifier.persist_notification_payload(quote("plans-only", current_price=0)), True)

        write = dr.write_ledger
        precheck = dr.precheck_snapshot_baseline
        for failure in ("save_pushed_plans", "save_last_push_price", "save_push_snapshot", "mark_snapshot"):
            self.path.unlink()
            observed = []

            def observe(**kwargs):
                with dr.snapshot_transaction() as pending_snapshot:
                    observed.append(pending_snapshot["event"])
                return precheck(**kwargs)

            def fail_mark(path, ledger):
                if ledger["baselines"]:
                    raise OSError("ledger unavailable")
                write(path, ledger)

            fault = (patch.object(dr, "write_ledger", side_effect=fail_mark) if failure == "mark_snapshot"
                     else patch.object(notifier, failure, side_effect=OSError("disk full")))
            with fault, patch.object(dr, "precheck_snapshot_baseline", side_effect=observe):
                self.assertIs(self.deliver(quote(failure)), True)
            self.assertEqual(len(observed), 1)
            self.assertIs(observed[0]["snapshot_persisted"], False)
            self.assertIs(read(self.path)["events"][0]["snapshot_persisted"], False)
            self.assertEqual(read(self.path)["baselines"], {})

    def test_g02_compensation_snapshot_truth_and_non_persisting_event_never_blocks_earlier_quote_baseline(self):
        for i, changes in enumerate(NO_BASELINE):
            sid = f"return{i}"
            self.seed([pending(sid, **changes)], subscription(sid))
            self.assertEqual(main.compensate_pending_notifications()["compensated"], 1)
            ledger = read(self.path)
            event, = ledger["events"]
            channel = event["channels"]["email"]
            self.assertEqual((channel["status"], channel["compensation_state"]), ("accepted", "compensated"))
            self.assertIs(event["snapshot_persisted"], False)
            self.assertEqual(ledger["baselines"], {})

        for i, changes in enumerate(NO_BASELINE[1:]):
            self.path.unlink()
            sid = f"delayed{i}"
            slow = quote(sid)
            context = copy_context()
            with patch.object(dr, "timestamp", return_value="2026-12-01T00:00:00Z"):
                context.run(dr.begin_attempt, slow, slow)
            with patch.object(dr, "timestamp", return_value="2026-12-01T00:00:01Z"):
                self.assertTrue(self.deliver(quote(sid, **changes)))
            self.assertIs(read(self.path)["events"][0]["snapshot_persisted"], False)
            self.assertEqual(read(self.path)["baselines"], {})
            context.run(main._log_delivery_channels, subscription(sid), ROUTE, "email", True, None)
            self.assertTrue(context.run(main._persist_delivered_payload, slow, ROUTE))
            ledger = read(self.path)
            winner = ledger["events"][1]
            self.assertIs(winner["snapshot_persisted"], True)
            self.assertEqual(ledger["baselines"][dr.baseline_scope_key(winner)]["event_id"], winner["event_id"])
            self.check_baselines(slow)

    def broken_delivery(self, payload, method, break_on, fault, outcome):
        self.path.unlink(missing_ok=True)
        calls = []

        class Stream(io.StringIO):
            def write(stream, text):
                if break_on in calls:
                    raise fault
                return super().write(text)

        def dispatch(name):
            calls.append(name)
            if name == break_on and isinstance(outcome, Exception):
                raise outcome
            return outcome if name == break_on else True

        with (patch.object(main, "send_email", side_effect=lambda *a: dispatch("email")),
              patch.object(main, "send", side_effect=lambda *a, **kw: dispatch("pushplus")),
              patch.object(main, "safe_log_json", side_effect=fault),
              patch.object(main, "safe_log", side_effect=fault),
              patch.object(main.logging, "warning", side_effect=fault),
              redirect_stdout(Stream()), redirect_stderr(Stream())):
            sent, exc = _capture(self.deliver, payload, method)
        self.assertIsNone(exc)
        self.assertEqual(calls, ["email", "pushplus"] if method == "both" and break_on == "pushplus" else [break_on])
        events = read(self.path)["events"]
        self.assertEqual(len(events), 1)
        return sent, events[0]

    def test_g03_post_send_receipt_persists_before_diagnostics_and_survives_broken_output_streams(self):
        order = []
        store = dr.store_event

        def recorded(*args, **kwargs):
            store(*args, **kwargs)
            order.append(("disk", len(read(self.path)["events"])))

        def diagnostic(label, record):
            if label == "[推送渠道] ":
                order.append("channels")

        def emit(message):
            if message == "[推送] 发送完成":
                order.append("complete")

        with (patch.object(dr, "store_event", side_effect=recorded),
              patch.object(main, "safe_log_json", side_effect=diagnostic),
              patch.object(main, "print", side_effect=emit, create=True)):
            self.assertTrue(self.deliver(quote("order")))
        self.assertEqual(order, [("disk", 1), "channels", "complete"])
        scenarios = (("email", "email", True), ("pushplus", "pushplus", True),
                     ("both", "email", True), ("both", "pushplus", True),
                     ("email", "email", False), ("pushplus", "pushplus", False))
        faults = (BrokenPipeError(), OSError(errno.ENOSPC, "full"), OSError(errno.EINVAL, "invalid"),
                  ValueError("I/O operation on closed file"))
        for i, fault in enumerate(faults):
            for j, (method, channel, accepted) in enumerate(scenarios):
                payload = quote(f"output{i}-{j}")
                sent, event = self.broken_delivery(payload, method, channel, fault, accepted)
                self.assertIs(sent, accepted)
                self.assertIs(event["snapshot_persisted"], accepted)
                self.assertEqual(event["channels"][channel]["status"], "accepted" if accepted else "rejected")
                if method == "both":
                    self.assertEqual(event["channels"]["email"]["status"], "accepted")
                    self.assertEqual(event["channels"]["pushplus"]["status"],
                                     "not_attempted" if channel == "email" else "accepted")
                if sent:
                    self.check_baselines(payload)

    def test_g04_post_dispatch_unknown_timeout_under_broken_stdout_preserves_manual_review_blocked_receipt(self):
        for method in ("email", "pushplus"):
            for failure in (TimeoutError(), SMTPServerDisconnected("disconnected")):
                sent, event = self.broken_delivery(quote("unknown"), method, method, BrokenPipeError(), failure)
                self.assertIs(sent, False)
                channel = event["channels"][method]
                self.assertEqual((channel["status"], channel["compensation_state"]),
                                 ("timeout_unknown", "manual_review_blocked"))
                with patch.object(main, "safe_log_json", side_effect=BrokenPipeError()):
                    summary = main.compensate_pending_notifications()
                self.assertEqual((summary["blocked"], summary["checked"]), (1, 0))
                self.hooks["send_email"].assert_not_called()
                self.hooks["send"].assert_not_called()
        with patch.object(notifier, "save_pushed_plans", side_effect=OSError("full")):
            sent, event = self.broken_delivery(quote("fault"), "email", "email", BrokenPipeError(), True)
        self.assertTrue(sent)
        self.assertIs(event["snapshot_persisted"], False)
        self.assertEqual(read(self.path)["baselines"], {})

    def corrupt_rows(self):
        rows = [(value, "not_object") for value in (None, 42, CANARY, [CANARY])]

        def add(key, value, reason, *, channel=False, method="email", missing=False):
            event = pending("SUB_HEALTHY_1", method)
            event["subscription_label"] = CANARY
            item = event["channels"]["email"] if channel else event
            if missing:
                del item[key]
            else:
                item[key] = value
            rows.append((event, reason))

        for key in ("event_id", "subscription_id", "route"):
            add(key, None, "invalid_" + key, missing=True)
            for value in ("", "  ", 101, {}):
                add(key, value, "invalid_" + key)
        add("channels", None, "invalid_channels", missing=True)
        for value in (None, [], {}, {"email": {}}, {"email": [], "pushplus": {}}):
            add("channels", value, "invalid_channel_state" if value and len(value) == 2 else "invalid_channels")
        for key, values in (
            ("status", (CANARY, [], None)), ("compensation_state", ([CANARY], "bogus", None)),
            ("compensation_attempts", (True, "1", None, -1)), ("recipient_fingerprint", (42, {})),
            ("claim_attempt_id", (" ", 1)),
        ):
            for value in values:
                add(key, value, "invalid_channel_state", channel=True)
        add("pushplus_title", None, "invalid_pushplus_title", method="pushplus", missing=True)
        add("pushplus_title", {}, "invalid_pushplus_title", method="pushplus")
        return rows

    def test_g05_corrupt_sibling_receipts_are_isolated_while_healthy_subscriptions_compensate_idempotently(self):
        first, second = "SUB_HEALTHY_1", "SUB_HEALTHY_2"
        rows = self.corrupt_rows()
        duplicate = dict(pending(first), event_id=CANARY)
        bad = [e for e, _ in rows] + [duplicate, deepcopy(duplicate)]
        a, b = pending(first), pending(second, "pushplus")
        self.seed([*bad[:3], a, *bad[3:-1], b, bad[-1]], subscription(first), subscription(second, "pushplus"))
        with patch.object(main, "persist_notification_payload", wraps=notifier.persist_notification_payload) as persist:
            summary, exc = _capture(main.compensate_pending_notifications)
        self.assertIsNone(exc)
        self.assertEqual((summary["corrupt_entries"], summary["compensated"], summary["checked"]), (len(bad), 2, 2))
        for event, reason in rows:
            self.assertEqual(dr.inspect_receipt_event(event), reason)
        for hook in ("render_email", "render_pushplus_sections", "send_email", "send"):
            self.hooks[hook].assert_called_once()
        self.assertEqual([c.args[0]["subscription_id"] for c in persist.call_args_list], [first, second])
        for sid in (first, second):
            self.check_baselines(quote(sid))
        ledger = read(self.path)
        self.assertEqual(set(ledger["baselines"]), {first + "::default", second + "::default"})
        quarantined = [e for e in ledger["events"] if dr.inspect_receipt_event(e)]
        self.assertEqual(len(quarantined), len(bad))
        self.assertEqual(quarantined[-1]["event_id"], quarantined[-2]["event_id"])
        self.assertTrue(quarantined[-1]["event_id"])
        self.assertIn("[渠道补偿][坏回执隔离]", self.output.getvalue())
        for text in (self.output.getvalue(), self.path.read_text(encoding="utf-8")):
            self.assertNotRegex(text.lower(), "canary|@|token")
        for isolated in (False, True):
            if isolated:
                self.seed(bad)
            before = self.path.read_bytes()
            with patch.object(dr, "write_ledger", wraps=dr.write_ledger) as writer:
                again = main.compensate_pending_notifications()
            self.assertEqual((again["checked"], again["compensated"], again["corrupt_entries"]), (0, 0, len(bad)))
            writer.assert_not_called()
            self.assertEqual(before, self.path.read_bytes())
            self.assertNotRegex(self.output.getvalue().lower(), "canary|@|token")

    def test_g06_ledger_helpers_survive_corrupt_entries_while_preserving_g05_blocked_and_biz04_backup_gates(self):
        from test_runtime_backup import _empty_permission_metadata, _runtime_fixture

        blocked = pending("broken")
        blocked["route"] = CANARY
        blocked["channels"]["pushplus"] = None
        blocked["channels"]["email"].update(status="timeout_unknown",
                                           compensation_state="manual_review_blocked", reason_code=CANARY)
        self.seed([None, blocked, 4, [CANARY]])
        summary, exc = _capture(main.compensate_pending_notifications)
        self.assertIsNone(exc)
        self.assertEqual((summary["blocked"], summary["checked"], summary["corrupt_entries"]), (1, 0, 4))
        self.hooks["send_email"].assert_not_called()
        self.hooks["send"].assert_not_called()
        self.assertEqual(len(dr.list_manual_review_claims(self.path)), 1)
        self.assertTrue(self.deliver(quote("initial")))
        ledger = read(self.path)
        self.assertIs(ledger["events"][-1]["snapshot_persisted"], True)
        self.assertEqual(ledger["capacity_status"]["blocked_count"], 1)
        self.assertNotIn(CANARY, self.path.read_text(encoding="utf-8"))
        claim, = dr.list_manual_review_claims(self.path)
        self.assertEqual((claim["channel"], claim["status"], claim["compensation_state"]),
                         ("email", "timeout_unknown", "manual_review_blocked"))
        self.assertNotIn(CANARY, json.dumps(claim))

        valid = pending("good")
        bogus = dict(pending("good"), channels={}, snapshot_persisted=True, event_seq=999)
        ledger = dict(events=[valid, None, bogus, blocked], baselines={})
        self.assertIsNone(dr.newer_event(ledger["events"], 0))
        self.assertTrue(dr.evaluate_baseline_guard(ledger, valid)["allowed"])
        for i in range(205):
            settled = pending(f"done{i}")
            settled["channels"]["email"].update(status="accepted", compensation_state="none")
            ledger["events"].append(settled)
        cap = dr.rebalance_ledger(ledger)
        self.assertEqual((len(ledger["events"]), cap["active_count"], cap["blocked_count"], cap["pending_count"]),
                         (200, 2, 1, 1))
        self.assertEqual(ledger["baselines"], {})
        self.assertEqual(sum(map(dr.has_blocked_channel, ledger["events"])), 1)
        self.assertIn(valid, ledger["events"])

        project, data = _runtime_fixture(self.root / "backup")
        path = data / "delivery_receipts.json"
        path.write_text("{corrupt", encoding="utf-8")
        options = dict(project_root=project, data_root=data, output_dir=self.root / "archives",
                       permission_metadata_builder=_empty_permission_metadata)
        with self.assertRaises(runtime_backup.RuntimeStateValidationError):
            runtime_backup.create_runtime_backup(**options)
        backup = runtime_backup.create_runtime_backup(**options, forensic=True)
        self.assertTrue(Path(backup["archive_path"]).is_file())
        with self.assertRaisesRegex(ValueError, "Delivery receipt ledger unreadable"):
            dr.read_ledger(path)
        good = dict(schema_version=dr.SCHEMA, events=[])
        for invalid in (None, [], {}, dict(good, schema_version="v0"), dict(good, events={}),
                        dict(good, baselines=[]), dict(good, baselines={"bad": 2}), dict(good, capacity_status={})):
            path.write_text(json.dumps(invalid), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unexpected delivery receipt ledger schema"):
                dr.read_ledger(path)


class IndependentGuards(OfflineCase):
    def run_checks(self, *checks):
        result = unittest.TestSuite(checks).run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (len(checks), [], [], []))

    def test_g07_scoped_protected_modules_eof_ast_no_live_api_and_sqlite_contracts_hold(self):
        from test_email_no_live_api_sink import EmailNoLiveApiSinkContractTest
        from test_pushplus_no_live_api_sink import PushPlusNoLiveStaticContractTest
        from test_sqlite_connection_lifecycle import SqliteConnectionLifecycleContractTest

        self.assertEqual(len(PROTECTED), 31)
        self.assertEqual(len(constraint_fingerprint.CONSTRAINT_FINGERPRINT_FIELDS), 54)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        self.assertEqual(sum(map(len, LOCKS.values())), 19)
        for name, locks in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            for fn, expected in locks.items():
                node, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn]
                segment = ast.get_source_segment(source, node)
                self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), expected, fn)
            if name == "main.py":
                delivery, = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                             and n.name == "_deliver_notification"]
                signature = ast.parse("def f(sub: dict, route: str, message_kwargs: dict) -> bool: pass").body[0]
                self.assertEqual(ast.dump(delivery.args), ast.dump(signature.args))
                self.assertEqual(ast.dump(delivery.returns), ast.dump(signature.returns))
                self.assertEqual(sum(isinstance(x, ast.keyword) and x.arg == "title"
                                     and isinstance(x.value, ast.BinOp) for x in ast.walk(delivery)), 2)
                calls = {n.func.id for n in ast.walk(delivery)
                         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
                self.assertTrue({"send_email", "send", "_log_delivery_channels", "render_email",
                                 "render_detail_html", "render_pushplus_sections", "_save_result_for_page",
                                 "_persist_delivered_payload", "delivery_payload_with_detail_token"} <= calls)
                tail = ast.parse('if __name__ == "__main__": raise SystemExit(run_cli())').body[0]
                self.assertEqual(ast.dump(tree.body[-1]), ast.dump(tail))
        self.assertEqual(dr.SCHEMA, "delivery_receipts_v1")
        self.run_checks(
            EmailNoLiveApiSinkContractTest("test_scope_comment_and_first_business_statement_are_exact"),
            PushPlusNoLiveStaticContractTest("test_gate_is_first_business_statement_and_branch_is_fixed"),
            PushPlusNoLiveStaticContractTest("test_pushplus_network_gateway_call_graph_is_exact"),
            SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry"),
            SqliteConnectionLifecycleContractTest("test_every_registered_connect_has_an_explicit_close_owner"),
            SqliteConnectionLifecycleContractTest("test_true_readonly_connectors_enable_query_only"),
        )

    def test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_hold(self):
        from tests.test_return_phase_processing import ReturnPhaseProcessingTest

        payload = read(FIXTURES / "frozen_email/economy_payload.json")
        push = notifier.render_pushplus_sections(deepcopy(payload))
        texts = (notifier.render_email(deepcopy(payload))[1], notifier.prepare_push_render(push).content,
                 notifier.render_detail_html(deepcopy(payload)))
        self.assertEqual([(len(b), hashlib.sha256(b).hexdigest()) for b in
                          (text.encode("utf-8") for text in texts)], [
            (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        ])
        variants = list(examples())
        self.assertEqual(len(variants), 22)
        for key, _, normal, edited, expected in variants:
            self.assertEqual(normal, expected, key)
            self.assertEqual(main.normalize_subscription(edited), normal, key)
        self.run_checks(ReturnPhaseProcessingTest("test_normal_roundtrip_baseline"))
