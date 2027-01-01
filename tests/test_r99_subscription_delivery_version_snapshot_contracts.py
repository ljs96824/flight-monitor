"""Bind delayed delivery to the subscription used to produce the original quote."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import logging
import os
from pathlib import Path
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
import storage
import web_form
from web_test_utils import enable_csrf


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
SID = "7ed2fe9d-0e9f-4b50-98aa-c1be5373729a"
OTHER = "4fc36407-9b93-466b-9fb7-0c7eaafa9243"
CHANGED = "cancelled_subscription_version_changed"
INVALID = "cancelled_subscription_version_invalid"
CANARY = "canary-secret-value"
PROTECTED = {
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "web_form.py": (133576, "ce6dd0b620208cef3c18a8f9ac18c4d14fe1a06775ebbc17b84724bdb36d5aff"),
    "subscription_repository.py": (13893, "504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "notification_config.py": (1941, "df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452"),
    "detail_access.py": (2111, "bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01"),
    "pushplus_sections.py": (7095, "abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "notifier.py": (682808, "f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717"),
    "analyzer.py": (585242, "b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae"),
    "form_structure.py": (56268, "3488a7b3a3e845273fa437d95b6358aea8403fad3051730eb43354bd06ca7e59"),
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
        "_deliver_notification": "99b6c2c75fe05845b4a2c9a9c4aa1d3f48ebceecd27baf4289f4a8a9716248bf",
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


def trip_form(**overrides):
    values = dict(
        form_page="full", monitor_mode="precise", origin_select="上海", destination="大阪",
        route_type="international", depart_date="2027-10-01", return_date="2027-10-07",
        round_trip="true", date_flexibility="0", return_date_flexibility="0",
        travel_scenario="personal", passenger_count="2", adult_count="2",
        child_count="0", elderly_count="0", infant_count="0", cabin_arrangement="economy_all",
        origin_airport_preference="all", transfer_policy="reasonable", baggage="unknown",
        refund_flexibility="not_needed", lcc_policy="any", exclude_airlines="",
        price_strategy="explicit", max_budget="3500", target_price="2200",
        max_budget_scope="per_person", target_price_scope="per_person",
        notification_method="both", notification_email="r99@example.com",
        notification_frequency="important_only", primary_goal="buy_timing",
    )
    return fields(values | overrides)


def trip(**overrides):
    return dict(web_form.build_subscription(trip_form(**overrides)), subscription_id=SID)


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
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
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
        self.path = root / "receipts.json"
        for module, name, path in (
            (main, "DELIVERY_RECEIPTS_PATH", self.path), (main, "SUBSCRIPTIONS_PATH", self.subs),
            (web_form, "SUBSCRIPTIONS_PATH", self.subs), (web_form, "FEEDBACK_PATH", root / "feedback.json"),
            (web_form, "PAGE_PAYLOADS_DIR", root / "pages"), (config_loader, "RUNTIME_CONFIG_PATH", root / "empty.yaml"),
            (storage, "DB_PATH", root / "prices.db"), (plan_tracker, "DEFAULT_DATA_DIR", root / "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", root / "feedback.json"),
            (api_usage, "DEFAULT_USAGE_PATH", root / "usage.json"),
        ):
            self.enterContext(patch.object(module, name, path))


class DeliveryVersionContracts(OfflineCase):
    def setUp(self):
        super().setUp()
        self.enterContext(dr.retry_attempt())
        self.hooks = {
            name: self.enterContext(patch.object(main, name, return_value=value))
            for name, value in (("render_email", ("subject", "html", {})), ("render_pushplus_sections", "body"),
                                ("send_email", True), ("send", True), ("persist_notification_payload", None))
        }
        self.enterContext(patch.dict(web_form.app.config, TESTING=True))
        self.start = self.enterContext(patch.object(web_form, "start_background_collection",
                                                    return_value={"status": "started", "entrypoint": "web"}))

    def version_function(self):
        fn = getattr(dr, "subscription_delivery_version", None)
        self.assertTrue(callable(fn), "subscription_delivery_version is required")
        return fn

    def write_subs(self, *records):
        self.subs.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def post(self, **values):
        client = web_form.app.test_client()
        enable_csrf(client)
        self.start.reset_mock()
        response = client.post("/subscribe", data=trip_form(subscription_index=SID, **values))
        self.assertEqual(response.status_code, 302)
        self.start.assert_called_once()
        return read(self.subs)[0]

    def ledger(self):
        return dr.read_ledger(self.path)

    def event(self):
        return self.ledger()["events"][0]

    def append(self, sub, method="both", accepted=False, blocked=False, persisted=True):
        level = sub["notification_goals"].get("privacy_level", "full")
        payload = dict(route="PVG-KIX", current_price=2100, notification_privacy_level=level)
        dr.begin_attempt(payload, payload)
        if blocked:
            dr.record_channel_attempt("email", status="timeout_unknown", reason_code="dispatch_interrupted")
        main._log_delivery_channels(sub, "PVG-KIX", method, accepted, False)
        if accepted and persisted:
            dr.mark_snapshot(True, namespace=main._snapshot_namespace())

    def seed(self, sub, *, method="both", current=None, **flags):
        self.path.unlink(missing_ok=True)
        for hook in self.hooks.values():
            hook.reset_mock(side_effect=True)
        self.write_subs(sub if current is None else current)
        self.append(sub, method, **flags)
        event = self.event()
        self.assertIn("delivery_version", event)
        self.assertRegex(event["delivery_version"], r"^[0-9a-f]{64}$")
        self.assertNotIn("delivery_version_error", event)
        self.assertEqual(event["delivery_version"], self.version_function()(sub))
        return event

    def scan(self):
        return main.compensate_pending_notifications(self.path, self.subs)

    def no_dispatch(self, renders=0):
        self.assertEqual(sum(self.hooks[k].call_count for k in ("render_email", "render_pushplus_sections")), renders)
        for k in ("send_email", "send", "persist_notification_payload"):
            self.hooks[k].assert_not_called()

    def changed(self, current):
        before = self.event()
        for state in before["channels"].values():
            self.assertEqual(state["compensation_state"], "pending")
        self.assertEqual(self.scan()["cancelled"], 2)
        self.no_dispatch()
        self.assertEqual(self.ledger()["baselines"], {})
        for state in self.event()["channels"].values():
            self.assertEqual((state["compensation_state"], state["reason_code"], state["compensation_attempts"]),
                             ("cancelled", CHANGED, 0))
            self.assertEqual(state["event_delivery_version"], before["delivery_version"])
            self.assertEqual(state["current_delivery_version"], self.version_function()(current))
            self.assertNotEqual(state["event_delivery_version"], state["current_delivery_version"])
            self.assertTrue(state["terminated_at"])
        saved = self.path.read_bytes()
        self.assertEqual(self.scan()["checked"], 0)
        self.assertEqual(self.path.read_bytes(), saved)

    def compare_trips(self, old, new):
        self.seed(old, current=new)
        self.changed(new)

    def test_g01_origin_destination_and_active_airport_mutations_cancel_pending_receipts_without_dispatch(self):
        original = trip()
        self.seed(original)
        self.changed(self.post(destination="东京"))
        self.compare_trips(trip(destination="KIX"), trip(destination="NRT"))
        self.compare_trips(original, trip(origin_select="杭州"))
        for key, codes in (("origin_airports_active", ["PVG", "SHA"]),
                           ("destination_airports_active", ["KIX", "ITM"])):
            start = dict(original, **{key: codes})
            self.compare_trips(start, dict(start, **{key: codes[:1]}))
        self.compare_trips(original, trip(origin_airport_preference="PVG"))

    def test_g02_trip_dates_roundtrip_mode_same_day_and_flexibility_mutations_cancel_pending_receipts(self):
        self.version_function()
        original = trip()
        for changes in ({"depart_date": "2027-10-02"}, {"return_date": "2027-10-08"},
                        {"same_day_round_trip": "true"}, {"date_flexibility": "3"},
                        {"return_date_flexibility": "3"}):
            self.compare_trips(original, trip(**changes))
        one_way = trip(round_trip="false", return_date="")
        self.compare_trips(original, one_way)
        self.compare_trips(one_way, original)
        updated = trip(destination="东京", depart_date="2027-10-02")
        self.seed(original, current=updated)
        self.append(updated, method="email", accepted=True, persisted=False)
        self.changed(updated)

    def test_g03_passenger_counts_categories_team_headcount_and_cabin_allocation_mutations_cancel_pending_receipts(self):
        self.version_function()
        for key in ("adult_count", "child_count", "elderly_count", "infant_count"):
            self.compare_trips(trip(), trip(**{key: "3" if key == "adult_count" else "1"}))
        quick = dict(monitor_mode="quick", form_page="quick")
        self.compare_trips(trip(**quick, passenger_count="1"), trip(**quick, passenger_count="2"))
        team = dict(travel_scenario="business", adult_count="1")
        self.compare_trips(trip(**team, team_passenger_count="12"), trip(**team, team_passenger_count="18"))
        self.compare_trips(trip(), trip(cabin_arrangement="business_all"))
        mixed = trip(cabin_arrangement="mixed", cabin_business_adult="1", cabin_economy_adult="1")
        self.compare_trips(trip(), mixed)
        self.compare_trips(mixed, trip(cabin_arrangement="mixed", cabin_business_adult="2", cabin_economy_adult="0"))

    def corrupted(self, *, current=None, damage=None):
        original = trip()
        self.seed(original)
        other = dict(trip(notification_method="email"), subscription_id=OTHER)
        self.append(other, method="email")
        self.write_subs(current if current is not None else original, other)
        if damage:
            ledger = self.ledger()
            ledger["events"][0].update(damage)
            dr.write_ledger(self.path, ledger)
        summary = self.scan()
        self.assertEqual((summary["cancelled"], summary["compensated"]), (2, 1))
        for state in self.event()["channels"].values():
            self.assertEqual(state["reason_code"], INVALID)
            self.assertEqual(state["version_error"], "event_invalid" if damage else "current_invalid")
            self.assertIsNone(state["event_delivery_version" if damage else "current_delivery_version"])
            self.assertEqual(state["compensation_attempts"], 0)
        self.assertNotIn(CANARY, self.path.read_text(encoding="utf-8"))
        self.assertNotIn(CANARY, self.output.getvalue())
        self.assertEqual(self.ledger()["events"][1]["channels"]["email"]["compensation_state"], "compensated")
        for k in ("render_email", "send_email", "persist_notification_payload"):
            self.hooks[k].assert_called_once()
        for k in ("render_pushplus_sections", "send"):
            self.hooks[k].assert_not_called()

    def test_g04_flight_constraints_budget_scopes_quick_updates_and_corrupt_versions_fail_closed(self):
        version = self.version_function()
        for field, value in (("transfer_policy", "direct_only"), ("baggage", "required"),
                             ("refund_flexibility", "required"), ("exclude_airlines", "CA"),
                             ("lcc_policy", "exclude_lcc"), ("price_strategy", "low_price_alert"),
                             ("max_budget", "3000"), ("target_price", "2000"),
                             ("max_budget_scope", "all"), ("target_price_scope", "all")):
            self.compare_trips(trip(), trip(**{field: value}))
        for field, value in (("time_preference", "daytime"), ("airline_policy", "prefer_full_service"),
                             ("accept_self_transfer", "true"), ("refund_flexibility", "required")):
            self.seed(trip(time_preference="unlimited"))
            self.assertTrue(web_form.update_subscription_preference(SID, field, value))
            self.changed(read(self.subs)[0])
        conflict = trip(travel_scenario="business", team_passenger_count="12", adult_count="12")
        conflict["hard_constraints"]["team_passenger_count"] = 18
        for invalid in (dict(trip(), destination="火星"), dict(trip(), lcc_policy="invalid"),
                        dict(trip(), origin_airports_active=[{}]), conflict,
                        dict(trip(), validation_status="invalid"), dict(trip(), invalid_reason=CANARY),
                        dict(trip(), constraints=[])):
            self.corrupted(current=invalid)
        for damaged in ({"delivery_version": CANARY}, {"delivery_version": None},
                        {"delivery_version": "F" * 64}, {"delivery_version_error": CANARY}):
            self.corrupted(damage=damaged)
        self.assertIsNotNone(version([]))
        self.path.unlink()
        self.append(dict(trip(), invalid_reason=CANARY))
        event = self.event()
        self.assertEqual(event["delivery_version_error"], "invalid_at_creation")
        self.assertNotIn("delivery_version", event)
        self.assertNotIn(CANARY, self.path.read_text(encoding="utf-8"))

    def test_g05_raw_normalized_idempotence_non_version_edits_sibling_preservation_and_manual_review_safety(self):
        version = self.version_function()
        variants = list(examples())
        self.assertEqual(len(variants), 22)
        for key, raw, normal, edited, _ in variants:
            expected = version(raw)
            self.assertRegex(expected, r"^[0-9a-f]{64}$", key)
            self.assertEqual((version(normal), version(edited)), (expected, expected), key)
            both = dict(method="both", email="sink@example.com")
            self.seed(dict(normal, subscription_id=SID, notification_goals=both),
                      current=dict(raw, subscription_id=SID, notification_goals=both))
            self.assertEqual(self.scan()["compensated"], 2, key)

        sub = trip(notification_privacy_level="minimal")
        self.seed(sub)
        updated = self.post(notification_privacy_level="full", notification_frequency="daily_digest",
                            primary_goal="cheaper_date", notification_email="R99@EXAMPLE.COM")
        updated.update(name="changed", updated_at="2027-01-01", last_attempt={"status": "ok"}, _index=12)
        self.write_subs(updated)
        self.assertEqual(version(updated), version(sub))
        self.assertEqual(self.scan()["compensated"], 2)
        for k in ("render_email", "render_pushplus_sections"):
            self.assertEqual(self.hooks[k].call_args.args[0]["notification_privacy_level"], "minimal")

        self.seed(trip(), current=trip(destination="东京"), accepted=True)
        saved = self.ledger()["baselines"]
        self.assertTrue(saved)
        self.assertEqual(self.scan()["cancelled"], 1)
        self.no_dispatch()
        event = self.event()
        self.assertTrue(event["snapshot_persisted"])
        self.assertEqual(self.ledger()["baselines"], saved)
        self.assertEqual(event["channels"]["pushplus"]["reason_code"], CHANGED)
        email = event["channels"]["email"]
        self.assertEqual((email["status"], email["compensation_state"]), ("accepted", "none"))

        event = self.seed(trip(), current=trip(destination="东京"), method="email", blocked=True)
        self.assertEqual(self.scan()["blocked"], 1)
        self.assertEqual(self.event()["channels"]["email"]["compensation_state"], "manual_review_blocked")
        self.no_dispatch()
        dr.resolve_manual_review_claim(self.path, event_id=event["event_id"], channel="email",
                                       resolution="requeue_pending")
        self.assertEqual(self.scan()["cancelled"], 1)
        self.assertEqual(self.event()["channels"]["email"]["reason_code"], CHANGED)
        self.no_dispatch()

        self.assertIsNone(version(None))
        stub = dict(subscription_id=SID, notification_goals=trip()["notification_goals"],
                    basic={}, constraints=None, advanced_rules={"alerts": {"frequency": "important_only"}})
        self.assertIsNone(version(stub))
        self.path.unlink()
        self.append(stub)
        self.write_subs(stub)
        self.assertNotIn("delivery_version", self.event())
        self.assertNotIn("delivery_version_error", self.event())
        self.assertEqual(self.scan()["compensated"], 2)
        self.seed(trip(), current=trip(destination="东京"))
        legacy = self.ledger()
        del legacy["events"][0]["delivery_version"]
        dr.write_ledger(self.path, legacy)
        self.assertEqual(self.scan()["compensated"], 2)
        sparse = dict(origin="上海", destination="大阪", depart_date="2027-10-01")
        with patch.object(main, "safe_log") as log, redirect_stdout(io.StringIO()) as stdout:
            self.assertRegex(version(sparse), r"^[0-9a-f]{64}$")
            self.assertEqual(stdout.getvalue(), "")
            log.assert_not_called()

    def test_g06_inflight_claim_and_post_render_revalidation_abort_on_concurrent_version_change_preserving_cas(self):
        self.version_function()
        for channel, render in (("email", "render_email"), ("pushplus", "render_pushplus_sections")):
            for phase in ("after_claim", "render", "tamper", "operator"):
                event = self.seed(trip(), method=channel)
                changed = trip(destination="东京", depart_date="2027-10-02", adult_count="3")
                claim = main._claim_next_compensation

                def intercept(*args, **kwargs):
                    reserved = claim(*args, **kwargs)
                    if reserved and phase == "after_claim":
                        self.write_subs(changed)
                    return reserved

                def rendering(payload):
                    if phase == "render":
                        self.write_subs(changed)
                    elif phase == "tamper":
                        ledger = self.ledger()
                        ledger["events"][0]["delivery_version"] = "a" * 64
                        dr.write_ledger(self.path, ledger)
                    elif phase == "operator":
                        attempt = self.event()["channels"][channel]["claim_attempt_id"]
                        dr.resolve_manual_review_claim(self.path, event_id=event["event_id"], channel=channel,
                                                       expected_attempt_id=attempt, resolution="cancel")
                    return ("subject", "body", {}) if channel == "email" else "content"

                self.hooks[render].side_effect = rendering
                with patch.object(main, "_claim_next_compensation", side_effect=intercept):
                    summary = self.scan()
                self.no_dispatch(0 if phase == "after_claim" else 1)
                self.assertEqual(self.ledger()["baselines"], {})
                state = self.event()["channels"][channel]
                self.assertEqual(state["compensation_state"], "cancelled")
                if phase == "operator":
                    self.assertEqual(summary["claim_conflicts"], 1)
                    self.assertEqual(state["reason_code"], "manual_review_cancelled")
                    self.assertEqual(state["manual_resolution"]["resolution"], "cancel")
                else:
                    self.assertEqual((summary["cancelled"], state["compensation_attempts"]), (1, 0))
                    self.assertNotIn("claim_attempt_id", state)
                    self.assertEqual(state["reason_code"], INVALID if phase == "tamper" else CHANGED)
                    if phase == "tamper":
                        self.assertEqual(state["version_error"], "snapshot_changed")
                        self.assertIsNone(state["event_delivery_version"])
                        self.assertIsNone(state["current_delivery_version"])


class IndependentGuards(OfflineCase):
    def run_checks(self, *checks):
        result = unittest.TestSuite(checks).run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (len(checks), [], [], []))

    def test_g07_scoped_protected_modules_constraint_fingerprint_freeze_eof_and_function_locks_hold(self):
        from test_email_no_live_api_sink import EmailNoLiveApiSinkContractTest
        from test_pushplus_no_live_api_sink import PushPlusNoLiveStaticContractTest
        from test_sqlite_connection_lifecycle import SqliteConnectionLifecycleContractTest

        self.assertEqual(len(PROTECTED), 32)
        self.assertEqual(len(constraint_fingerprint.CONSTRAINT_FINGERPRINT_FIELDS), 54)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        self.assertEqual(sum(map(len, LOCKS.values())), 20)
        for name, locks in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            for fn, expected in locks.items():
                node, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn]
                segment = ast.get_source_segment(source, node)
                self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), expected, fn)
            if name == "main.py":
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

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_baseline_hold(self):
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
