"""R83: revalidate pending notification receipts before claiming either transport."""
import ast
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import delivery_receipts as receipts
import main
import test_email_no_live_api_sink as email_sink
import test_pushplus_no_live_api_sink as push_sink
import test_sqlite_connection_lifecycle as sqlite_test
from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
from tests import test_r81_unbounded_budget_and_above_target_copy_contracts as r81


ROOT = Path(__file__).resolve().parents[1]
CREATED = "2026-12-17T23:00:00Z"
CHECKED = "2026-12-18T08:00:00+08:00"
QUOTE = "2026-12-17T22:50:00Z"
ADDRESS = "initial@example.invalid"
PROTECTED = {
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "form_concepts.py": (37206, "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "cabin_allocation.py": (7001, "4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "mixed_cabin.py": (12079, "cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2"),
    "price_estimator.py": (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "analyzer.py": (583835, "c2fcf686f2eebc736cbd4e69338d413367f0b1d6c0c1756a96d26e1cfd498988"),
    "notifier.py": (678109, "11039470d364dada701884ddb9cb76f376b8803a7edf7c238d509c23b89a4190"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
}


def subscription(method="both", email=ADDRESS, **goals):
    return {"id": "trip", "notification_goals": dict(method=method, email=email, **goals)}


class CompensationEligibility(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "delivery_receipts.json"
        self.subs = root / "subscriptions.json"
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="first-token"))
        self.enterContext(patch.object(main, "DELIVERY_RECEIPTS_PATH", self.path))
        self.enterContext(patch.object(main, "SUBSCRIPTIONS_PATH", self.subs))
        self.enterContext(receipts.retry_attempt())
        self.sinks = {}
        for name, result in (("render_email", ("subject", "body", {})), ("send_email", True),
                             ("render_pushplus_sections", "content"), ("send", True),
                             ("persist_notification_payload", True)):
            self.sinks[name] = self.enterContext(patch.object(main, name, return_value=result))

    def events(self):
        ledger = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(ledger["schema_version"], "delivery_receipts_v1")
        return ledger["events"]

    def seed(self, sub=None, *, email=False, push=None, created=CREATED):
        sub = sub or subscription()
        raw = {"collected_at": "时间待确认", "data_freshness": {"collected_at": QUOTE}}
        with patch.object(receipts, "timestamp", return_value=created):
            receipts.begin_attempt(raw, {"route": "PVG-KIX", "collected_at": CHECKED})
            main._log_delivery_channels(sub, "PVG-KIX", sub["notification_goals"]["method"], email, push)
        return self.events()[-1]

    def check(self, current, when=CHECKED):
        self.subs.write_text(json.dumps(current), encoding="utf-8")
        with patch.object(receipts, "timestamp", return_value=when):
            return main.compensate_pending_notifications()

    def assert_terminal(self, before, after, channel, outcome, reason, when=CHECKED):
        state = after["channels"][channel]
        self.assertEqual(state["compensation_state"], outcome)
        self.assertEqual(state["reason_code"], reason)
        self.assertEqual(state["terminated_at"], when)
        self.assertEqual(state["status"], before["channels"][channel]["status"])
        self.assertEqual(state["compensation_attempts"], before["channels"][channel]["compensation_attempts"])
        self.assertEqual(after.get("created_at"), before.get("created_at"))
        self.assertEqual(after["quote_observed_at"], QUOTE)
        self.assertEqual(after["updated_at"], when)

    def assert_no_dispatch(self):
        for sink in self.sinks.values():
            sink.assert_not_called()

    def test_g01_deleted_subscription_cancels_both_email_and_pushplus_without_dispatch(self):
        for current in ([], [dict(subscription(), status=" Deleted ")]):
            self.path.unlink(missing_ok=True)
            before = self.seed()
            result = self.check(current)
            self.assertEqual(result.get("cancelled"), 2)
            self.assertEqual(result["checked"], 2)
            for channel in ("email", "pushplus"):
                self.assert_terminal(before, self.events()[0], channel, "cancelled", "cancelled_subscription_deleted")
            self.assert_no_dispatch()

        self.path.unlink()
        self.seed(subscription("pushplus"))
        self.subs.unlink()
        frozen = self.path.read_bytes()
        with self.assertRaises(main.SubscriptionInputMissing):
            main.compensate_pending_notifications()
        with self.assertRaisesRegex(ValueError, "Invalid subscriptions for channel compensation"):
            self.check({})
        self.assertEqual(self.path.read_bytes(), frozen)
        self.assert_no_dispatch()

    def test_g02_paused_subscription_cancels_both_channels_and_stays_terminal(self):
        for flags in ({"status": "paused"}, {"enabled": False}, {"paused": True}):
            self.path.unlink(missing_ok=True)
            before = self.seed()
            result = self.check([dict(subscription("page_only"), **flags)])
            self.assertEqual(result.get("cancelled"), 2)
            for channel in ("email", "pushplus"):
                self.assert_terminal(before, self.events()[0], channel, "cancelled", "cancelled_subscription_paused")
            self.subs.unlink()
            with patch.object(receipts, "write_ledger") as write:
                again = main.compensate_pending_notifications()
                self.assertEqual((again["checked"], again["cancelled"]), (0, 0))
                write.assert_not_called()
            self.assert_no_dispatch()

    def test_g03_disabled_channel_cancels_only_closed_channel_preserving_accepted_or_enabled_sibling(self):
        before = self.seed(email=True)
        result = self.check([subscription("email")])
        self.assertEqual(result.get("cancelled"), 1)
        after = self.events()[0]
        self.assertEqual(after["channels"]["email"], before["channels"]["email"])
        self.assert_terminal(before, after, "pushplus", "cancelled", "cancelled_channel_disabled")
        self.assertEqual(after["channels"]["pushplus"]["observed_method"], "email")
        self.assert_no_dispatch()

        self.path.unlink()
        before = self.seed()
        self.assertEqual(self.check([subscription("page_only")])["cancelled"], 2)
        for channel in ("email", "pushplus"):
            self.assert_terminal(before, self.events()[0], channel, "cancelled", "cancelled_channel_disabled")
        self.assert_no_dispatch()

        self.path.unlink()
        before = self.seed()
        result = self.check([subscription("pushplus")])
        self.assertEqual((result["checked"], result["cancelled"], result["compensated"]), (2, 1, 1))
        after = self.events()[0]
        self.assert_terminal(before, after, "email", "cancelled", "cancelled_channel_disabled")
        self.assertEqual(after["channels"]["pushplus"]["status"], "accepted")
        self.sinks["render_email"].assert_not_called()
        self.sinks["send_email"].assert_not_called()
        self.sinks["send"].assert_called_once()
        self.sinks["persist_notification_payload"].assert_called_once()

    def test_g04_recipient_change_cancels_email_and_pushplus_without_redirect_or_secret_leak(self):
        before = self.seed(subscription(pushplus_token="old-push", topic="air"))
        current = subscription(email="new@example.invalid", pushplus_token="new-push", pushplus_topic="rail")
        result = self.check([current])
        self.assertEqual(result.get("cancelled"), 2)
        after = self.events()[0]
        for channel, old, new in (
            ("email", "email:initial@example.invalid", "email:new@example.invalid"),
            ("pushplus", "pushplus:old-push|topic:air", "pushplus:new-push|topic:rail"),
        ):
            self.assert_terminal(before, after, channel, "cancelled", "cancelled_recipient_changed")
            row = after["channels"][channel]
            self.assertEqual(row["recipient_fingerprint"], sha256(old.encode("utf-8")).hexdigest())
            self.assertEqual(row["current_recipient_fingerprint"], sha256(new.encode("utf-8")).hexdigest())
        for secret in ("new@example.invalid", "old-push", "new-push", "first-token"):
            self.assertNotIn(secret, self.path.read_text(encoding="utf-8") + self.output.getvalue())
        self.assertEqual(receipts.email_recipient_fingerprint("  INITIAL@Example.invalid "),
                         receipts.email_recipient_fingerprint(ADDRESS))
        self.assertEqual(receipts.email_recipient_fingerprint(" "), "")
        self.assertEqual(receipts.pushplus_recipient_fingerprint({}, env={}), "")
        self.path.unlink()
        self.seed(subscription("pushplus"))
        with patch.dict(os.environ, PUSHPLUS_TOKEN="replaced-token"):
            self.assertEqual(self.check([subscription("pushplus")])["cancelled"], 1)
        self.path.unlink()
        self.seed(subscription("email"))
        legacy = receipts.read_ledger(self.path)
        legacy["events"][0]["channels"]["email"].pop("recipient_fingerprint")
        legacy["events"][0]["recipient_email"] = ADDRESS
        receipts.write_ledger(self.path, legacy)
        self.assertEqual(self.check([current])["cancelled"], 1)
        self.assert_no_dispatch()

    def test_g05_twelve_hour_ttl_boundary_allows_exact_limit_and_expires_stale_events_preserving_timestamps(self):
        limit = "2026-12-18T19:00:00+08:00"
        late = "2026-12-18T19:00:01+08:00"
        for created in (CREATED, "invalid", None):
            self.path.unlink(missing_ok=True)
            before = self.seed(created=created)
            result = self.check([subscription()], late)
            self.assertEqual(result.get("expired"), 2)
            for channel in ("email", "pushplus"):
                self.assert_terminal(before, self.events()[0], channel, "expired", "expired_ttl", late)
            self.assertEqual(self.check([subscription()], late)["expired"], 0)
            self.assert_no_dispatch()
        self.assertEqual(receipts.DEFAULT_EVENT_TTL_SECONDS, 43200)
        self.path.unlink()
        self.seed()
        result = self.check([subscription(email=ADDRESS.upper())], limit)
        self.assertEqual((result["expired"], result["compensated"]), (0, 2))
        event = self.events()[0]
        self.assertEqual((event["created_at"], event["quote_observed_at"]), (CREATED, QUOTE))
        self.assertTrue(event["snapshot_persisted"])
        for key in ("send_email", "send", "persist_notification_payload"):
            self.sinks[key].assert_called_once()

    def test_g06_newer_same_subscription_event_supersedes_older_pending_event_including_same_second_append(self):
        before = self.seed()
        self.seed(email=True, push=True)
        newest = self.seed(email=True, push=True)
        self.seed(dict(subscription(), id="elsewhere"), email=True, push=True)
        result = self.check([subscription()])
        self.assertEqual(result.get("superseded"), 2)
        events = self.events()
        self.assertEqual([e["event_seq"] for e in events], [1, 2, 3, 4])
        for channel in ("email", "pushplus"):
            self.assert_terminal(before, events[0], channel, "superseded", "superseded_by_newer_event")
            self.assertEqual(events[0]["channels"][channel]["superseded_by_event_id"], newest["event_id"])
        self.assertEqual(self.check([subscription()])["superseded"], 0)
        self.assert_no_dispatch()

        self.path.unlink()
        self.seed()
        later = self.seed(email=True, push=True, created="2026-12-18T07:01:00+08:00")
        self.seed(email=True, push=True, created="2026-12-17T23:01:00Z")
        ledger = receipts.read_ledger(self.path)
        for event in ledger["events"]:
            event.pop("event_seq")
        receipts.write_ledger(self.path, ledger)
        self.assertEqual(self.check([subscription()])["superseded"], 2)
        recent = self.events()
        self.assertNotEqual(later["event_id"], recent[-1]["event_id"])
        self.assertEqual(recent[0]["channels"]["email"]["superseded_by_event_id"], recent[-1]["event_id"])
        self.assert_no_dispatch()

        self.path.unlink()
        self.seed(subscription("pushplus"))
        self.seed(dict(subscription(), id="other"), email=True, push=True)
        self.assertEqual(self.check([subscription()])["compensated"], 1)
        self.sinks["send"].assert_called_once()


class CompensationGuards(unittest.TestCase):
    def test_g07_untouched_protected_modules_ast_locks_eof_and_no_live_api_sinks_hold(self):
        self.assertEqual(len(PROTECTED), 22)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), sha256(raw).hexdigest()), expected, name)
        for name in ("main.py", "delivery_receipts.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), 1, name)
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        nodes = {f.name: f for f in ast.parse(source).body if isinstance(f, ast.FunctionDef)}
        locks = r55.SCOPES[("main.py", None)]
        self.assertEqual(len(locks), 6)
        for name, expected in locks.items():
            segment = ast.get_source_segment(source, nodes[name])
            self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), expected, name)
        email_sink.EmailNoLiveApiSinkContractTest("test_scope_comment_and_first_business_statement_are_exact").debug()
        for name in ("test_gate_is_first_business_statement_and_branch_is_fixed",
                     "test_pushplus_network_gateway_call_graph_is_exact"):
            push_sink.PushPlusNoLiveStaticContractTest(name).debug()
        sqlite_test.SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry").debug()

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
        r81.PriceCopyGuards(
            "test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact"
        ).debug()
