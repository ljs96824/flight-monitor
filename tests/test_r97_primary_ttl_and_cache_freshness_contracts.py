"""R97: shared request lifetimes and truthful collection provenance."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

import api_usage
import collection_plan as plans
import config_loader
import form_structure
import main
import notifier
import price_calendar
import request_cache as cache
from sources import aggregator
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
TRIP = ("PVG", "PEK", "2026-10-06")
SHANGHAI = timezone(timedelta(hours=8))
START = datetime(2026, 9, 30, 10)
PROTECTED = {
    "sources/fare_rules.py": (3669, "c7b0da8c0054b01019af3088fb8630949edccbc2490955fdb65dece6738af916"),
    "sources/juhe_source.py": (21312, "1969a55d15947c31edac73134735e18727bdb3a89b06f8aa9797beaa5b6eff3d"),
    "analyzer.py": (585242, "b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae"),
    "collector.py": (20050, "f77a1e1b534781eabf005f6c8cba602933de795ab90f50384e0d97a49dee030b"),
    "main.py": (199087, "933df9f07681b681c64eaf744b779c78a25569907a092846e5e95108a9de326d"),
    "web_form.py": (133576, "ce6dd0b620208cef3c18a8f9ac18c4d14fe1a06775ebbc17b84724bdb36d5aff"),
    "form_structure.py": (56268, "3488a7b3a3e845273fa437d95b6358aea8403fad3051730eb43354bd06ca7e59"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "form_concepts.py": (37206, "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6"),
    "subscription_repository.py": (13893, "504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "pushplus_sections.py": (7095, "abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "price_estimator.py": (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (32483, "387b229c93f05e05ac94b17485fc01121442276505d810a5316e769ea3103090"),
    "detail_access.py": (2111, "bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01"),
    "notification_config.py": (1941, "df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "cabin_allocation.py": (7001, "4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "mixed_cabin.py": (12079, "cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "test_same_day_business_mode.py": (77107, "066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "notifier.py": (682218, "e6433d111f389497f5f1b3f470893f63656e320219fef5394440ed5ccf473c36"),
    "sources/duffel_source.py": (15317, "9a3504bbd74012a6c67cd1dfdba9a618177f5a0766c9f1813b1bfed08f8a6ac8"),
    "collection_ledger.py": (22000, "d19d8851c8fbdcf0bbdc8716e6a59c34465fe69ab590f7864dc1149fa3625032"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "tests/test_calendar_timestamp_evidence.py": (16520, "99e8b9d97586f89f9a68bfbb5daaa460fbbd4f6e8be0e09de5b95fd090032dfb"),
    "request_cache.py": (54364, "ccb99f217dc5add8bb0f76623fb814e555b855049801d5ae8283bac9b845366f"),
    "tests/test_calendar_lowest_scope.py": (11801, "cf7807e05bb78f96f52c9e105ba2106a03e164109b747870d982081ca3dfc2c3"),
    "tests/test_calendar_price_finiteness.py": (12383, "ebc174165b56f6f98999ba9eb3757e5491e1e19f8b3e732050bd54652cc57b68"),
    "test_price_calendar_freshness.py": (13674, "bc0d7d824bdc11c5db0b865f3f308a9720ea33c2f37091545243906566d95411"),
    "price_calendar.py": (32579, "ed826b625b120144faae40c360e883ab6ae09037025a87ed8551ca8124161c00"),
    "test_source_factory_reachability.py": (38450, "099274ff406fd129037a9e3e4b343b76326e56db7eb323b69c5b156a0f1e2c23"),
}
ENDINGS = {
    "analyzer.py": 7,
    "delivery_receipts.py": 1,
    "detail_access.py": 1,
    "form_pages.py": 1,
    "form_structure.py": 1,
    "main.py": 1,
    "notifier.py": 18,
    "runtime_backup.py": 1,
    "subscription_repository.py": 1,
    "web_form.py": 1,
    "sources/duffel_source.py": 1,
    "request_cache.py": 1,
    "price_calendar.py": 1,
    "collection_plan.py": 1,
    "sources/aggregator.py": 1,
}
SCOPES = {
    "collection_plan.py": {
        "_build_request_outcome": "d577a06d39e723f9794446ce22e1426ee6a81041da0b6249e73d45f3108dd736",
        "_calendar_dates": "f8f0a3dd8256c13dc2191badee65c295ad7b0b7840622a13142f6fd0bece8246",
        "build_collection_plan": "bbc477ec937db5c1365f801994b0818281278e09a6350d23d113990e7ef08e2c",
    },
    "sources/aggregator.py": {
        "_merge_flight_fields": "2326655d5bdace5d7f653eb02c86e7a94085b2d946ce20c43df8a5c59a0c4d34",
        "build_default_sources": "59537046bef906e230d8d867d647008b7b9141a5b3170e417b0ecd9f86998740",
    },
    "request_cache.py": {
        "record_planned_source_skip": "d466de20ee2623975a0c9b5d87ecfa10694a92c4d13b2534ed6d738b9a831def",
        "cached_fetch": "c4c2affe1de70a7e0d166df8336522db10be99055d7dc6a5d5f9c4b39ab2a38a",
    },
    "price_calendar.py": {
        "calendar_record_is_eligible": "5e051ea2974d6bad27f57e7486202e20f784fe91fee5d3893a17fa7c7fab2127",
    },
}


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def form_fields(values):
    fields = MultiDict()
    for key, value in values.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                fields.add(key, "true" if item is True else str(item))
    return fields


class Clock(datetime):
    wall = START

    @classmethod
    def now(cls, tz=None):
        return cls.wall.replace(tzinfo=SHANGHAI).astimezone(tz) if tz else cls.wall


def quote(price, stamp):
    origin, dest, day = TRIP
    flight = dict(
        flight_combo="MU501", airline="China Eastern", price=price, currency="CNY",
        source="juhe", data_source="juhe", cabin_class="economy", stops=0, total_duration_min=150,
        departure_airport=origin, arrival_airport=dest, departure_date=day, departure_time="13:00",
        arrival_time="15:30", layovers=[], collected_at=stamp,
        segments=[dict(flight_no="MU501", airline="China Eastern", dep_airport=origin,
                       arr_airport=dest, dep_time=day + " 13:00", arr_time=day + " 15:30", duration_min=150)],
    )
    return dict(source="juhe", source_status="success", flights=[flight], raw={}, collected_at=stamp)


class LocalSource:
    name = "juhe"
    route_type = "domestic"

    def __init__(self):
        self.calls = []

    def fetch(self, origin, dest, day, cabin):
        self.calls.append((origin, dest, day, cabin))
        return quote(980, Clock.wall.isoformat())


class CollectionFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        self.network = self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("offline")))
        self.addCleanup(self.network.assert_not_called)
        for module, key, name in (
            (price_calendar, "DEFAULT_DATA_DIR", "calendar"), (storage, "DB_PATH", "prices.db"),
            (config_loader, "RUNTIME_CONFIG_PATH", "absent.yaml"), (api_usage, "DEFAULT_USAGE_PATH", "usage.json"),
            (web_form, "SUBSCRIPTIONS_PATH", "subscriptions.json"),
        ):
            self.enterContext(patch.object(module, key, root / name))
        for module in (price_calendar, plans):
            self.enterContext(patch.object(module, "shanghai_today", return_value=START.date()))
        self.enterContext(patch.object(Clock, "wall", START))
        self.enterContext(patch.object(cache, "datetime", Clock))
        self.enterContext(patch.object(cache, "append_round_evidence"))
        self.enterContext(patch.object(cache, "panel_reuse_result", return_value=None))
        self.log = self.enterContext(patch.object(cache, "safe_log"))
        cache.reset_for_tests(root / "cache")
        self.addCleanup(cache.reset_for_tests, None)
        self.source = LocalSource()
        self.key = cache.cache_key(self.source, *TRIP)
        self.path = cache._cache_path(self.key)
        self.agg = aggregator.FlightAggregator([self.source], route_type="domestic")

    def plan(self, returning=False):
        sub = dict(origin=TRIP[0], destination=TRIP[1], depart_date=TRIP[2], route_type="domestic",
                   round_trip=returning, return_date="2026-10-10", date_flexibility=0)
        return plans.build_collection_plan(
            subscriptions=[sub], source_builder=lambda *args, **kwargs: ([self.source], []),
            include_calendars=True,
        )

    def seed(self, age, stamp=None):
        fetched = (Clock.wall - timedelta(seconds=age)).isoformat()
        value = quote(1500, stamp or fetched)
        value.update(collection_state="fresh", collection_label="实时采集" + (stamp or fetched)[11:16])
        value["flights"][0].update(collection_state="fresh", collection_label=value["collection_label"])
        cache._write_persistent(self.key, value, source=self.source, fetched_at=fetched)
        self.assertTrue(self.path.is_file())

    def assert_origin(self, data, state, label):
        self.assertIsNotNone(data, self.agg.last_source_errors)
        info = data["collection_freshness"][0]
        self.assertEqual((info["state"], info["label"]), (state, label))
        self.assertEqual(data["fetch_evidence_units"][0]["collection_state"], state)
        flight = data["flights"][0]
        self.assertEqual((flight["collection_state"], flight["collection_label"]), (state, label))
        detail = flight["source_collection"]["juhe"]
        self.assertEqual((detail["state"], detail["label"]), (state, label))

    def test_g01_shared_primary_and_calendar_request_tightens_ttl_in_both_insertion_orders(self):
        for reason in ("主行程", "固定篮子"):
            for reverse in (False, True):
                plan = plans.CollectionPlan()
                primary = dict(reason=reason, ttl_seconds=900)
                calendar = dict(reason="低价日历", ttl_seconds=21600, panel_only=True,
                                conditional="search_has_candidates")
                for options in ((calendar, primary) if reverse else (primary, calendar)):
                    req = plan.add_request(self.source, *TRIP, **options)
                self.assertEqual(plan.unique_count, 1)
                self.assertEqual(req.ttl_seconds, 900)
                self.assertIs(req.panel_only, False)
                self.assertIsNone(req.conditional)
                self.assertEqual(req.reasons, {reason, "低价日历"})
                plan.add_request(self.source, *TRIP, ttl_seconds=-1)
                self.assertEqual(req.ttl_seconds, 0)
        for returning in (False, True):
            plan = self.plan(returning)
            primary = [r for r in plan._requests.values() if "主行程" in r.reasons]
            self.assertEqual(len(primary), 1 + int(returning))
            self.assertIn(self.key, {r.key for r in primary})
            for req in primary:
                self.assertIn("低价日历", req.reasons)
                self.assertEqual(req.ttl_seconds, 900)
            calendars = [r for r in plan._requests.values() if r.reasons == {"低价日历"}]
            self.assertTrue(calendars)
            self.assertEqual({r.ttl_seconds for r in calendars}, {21600})

    def test_g02_five_hour_persistent_cache_cannot_bypass_primary_date_fetch_when_calendar_shares_key(self):
        for age, calls, price in ((18000, 1, 980), (600, 0, 1500)):
            cache.reset_request_cache()
            self.source.calls.clear()
            cache.start_request_cache_round(f"age-{age}")
            self.seed(age)
            report = self.plan().execute()
            self.assertEqual(self.source.calls, [(*TRIP, "economy")] * calls)
            self.assertEqual((report.actual_requests, report.cache_hits), (calls, 1 - calls))
            data = self.agg.collect(*TRIP)
            self.assertIsNotNone(data)
            self.assertEqual(data["flights"][0]["price"], price)
            self.assertEqual(len(self.source.calls), calls)
            if calls:
                self.assert_origin(data, "fresh", "实时采集10:00")
            else:
                self.assert_origin(data, "cache_reused", "缓存复用09:50")

    def test_g03_standalone_aggregator_collect_marks_memory_and_disk_persistent_cache_hits_as_cache_reused(self):
        first = self.agg.collect(*TRIP)
        self.assertIsNotNone(first)
        self.assertEqual(first["request_cache_status"], "fresh")
        self.assert_origin(first, "fresh", "实时采集10:00")
        Clock.wall += timedelta(minutes=8)
        for mode in ("memory", "disk", "legacy"):
            if mode != "memory":
                cache._request_cache.clear()
            if mode == "legacy":
                record = json.loads(self.path.read_text(encoding="utf-8"))
                for row in (record["result"], record["result"]["flights"][0]):
                    for field in ("collection_state", "collection_label"):
                        row.pop(field)
                self.path.write_bytes(json.dumps(record).encode("utf-8"))
            disk = self.path.read_bytes()
            borrowed = deepcopy(cache._request_cache)
            calls = []

            def observe_fetch(*args, **kwargs):
                response = cache.cached_fetch(*args, **kwargs)
                calls.append(response)
                return response

            with (patch.object(cache, "_read_persistent", wraps=cache._read_persistent) as reader,
                  patch.object(aggregator, "cached_fetch", side_effect=observe_fetch)):
                hit = self.agg.collect(*TRIP)
            self.assertEqual(reader.call_count, int(mode != "memory"))
            self.assertIsNotNone(hit)
            self.assertEqual(hit["request_cache_status"], "cache")
            self.assert_origin(hit, "cache_reused", "缓存复用10:00")
            self.assertEqual([c[1:] for c in calls], [("cache", "persistent_cache")])
            self.assertEqual(self.path.read_bytes(), disk)
            if mode == "memory":
                self.assertEqual(cache._request_cache, borrowed)
            self.assertEqual(cache._request_cache[self.key]["result"], json.loads(disk)["result"])
            self.assertEqual(len(self.source.calls), 1)

    def test_g04_planned_round_pool_replay_distinguishes_same_round_live_fetch_from_cross_round_cache_reuse(self):
        for minute, state, label, coverage in (
            (0, "fresh", "实时采集10:00", "covered_quoted"),
            (8, "cache_reused", "缓存复用10:00", "covered_reused"),
        ):
            Clock.wall = START + timedelta(minutes=minute)
            cache.start_request_cache_round(f"round-{minute}")
            plan = self.plan()
            cache.activate_collection_plan(plan.request_keys, panel_only_keys=plan.panel_only_keys)
            report = plan.execute()
            self.assertEqual(report.actual_requests, int(minute == 0))
            self.assertEqual(self.key in cache._actual_request_keys_this_round, minute == 0)
            self.log.reset_mock()
            data = main.collect_for_airport_matrix(self.agg, [TRIP[0]], [TRIP[1]], TRIP[2], route_type="domestic")
            self.assertTrue(any("[本轮池命中]" in str(c) for c in self.log.call_args_list))
            self.assert_origin(data, state, label)
            self.assertEqual(data["airport_coverage"]["pair_records"][0]["state"], coverage)
            self.assertEqual(len(self.source.calls), 1)

    def test_g05_collect_from_outcomes_relabels_persistent_and_unfetched_in_round_reuse_without_mutating_outcome(self):
        req = plans.PlannedRequest(self.source, *TRIP)
        for status, kind, state, label in (
            ("success", None, "fresh", "实时采集10:00"),
            ("reused", "persistent_cache", "cache_reused", "缓存复用10:00"),
            ("reused", "in_round_cache", "cache_reused", "缓存复用10:00"),
            ("reused", "internal_source_cache", "cache_reused", "缓存复用10:00"),
            ("reused", "panel", "panel_reused", "面板复用10:00"),
        ):
            raw = quote(980, START.isoformat())
            for row in (raw, raw["flights"][0]):
                row.update(collection_state="panel_reused" if kind == "panel" else "fresh",
                           collection_label="面板复用10:00" if kind == "panel" else "实时采集10:00")
            outcome = plans._build_request_outcome(req, raw, cache_status="fresh" if not kind else "cache",
                                                  reuse_kind=kind)
            outcome = replace(outcome, execution_status=status, reuse_kind=kind)
            before = deepcopy(outcome.result)
            replay = self.agg.collect_from_outcomes(*TRIP, [outcome])
            self.assert_origin(replay, state, label)
            self.assertEqual(outcome.result, before)
            self.assertEqual(self.source.calls, [])

    def test_g06_utc_and_shanghai_aware_timestamps_render_cache_reuse_in_notifier_carriers_never_realtime(self):
        Clock.wall += timedelta(minutes=8)
        for stamp in ("2026-09-30T10:05:00+08:00", "2026-09-30T02:05:00Z"):
            cache._request_cache.clear()
            self.seed(180, stamp)
            hit = self.agg.collect(*TRIP)
            self.assertEqual(self.source.calls, [])
            self.assert_origin(hit, "cache_reused", "缓存复用10:05")
            payload = load_fixture("frozen_email/economy_payload.json")
            payload.update(data_freshness={"legs": [dict(hit["collection_freshness"][0], direction="去程")]},
                           collected_at=notifier._message_collected_time(hit, {}), freshness_minutes=3)
            source = notifier._email_source_body(deepcopy(payload))
            email = notifier.render_email(deepcopy(payload))[1]
            detail = notifier.render_detail_html(deepcopy(payload))
            push = notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content
            self.assertIn("价格更新:10:05", push)
            self.assertNotIn("实时采集", push)
            for text in (source, email, detail):
                self.assertIn("缓存复用10:05", text)
                self.assertNotIn("实时采集", text)

    def test_g07_scoped_protected_modules_ast_locks_and_trailing_newlines_hold(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), sum(map(len, SCOPES.values()))), (45, 15, 8))
        for path, expected in PROTECTED.items():
            raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, path)
        for path, count in ENDINGS.items():
            raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, path)
        for path, names in SCOPES.items():
            module = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
            for name, expected in names.items():
                nodes = [n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == name]
                self.assertEqual(len(nodes), 1, name)
                self.assertEqual(hashlib.sha256(ast.dump(nodes[0]).encode("utf-8")).hexdigest(), expected, name)

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
        from test_request_cache import RequestCacheTest
        from tests.test_return_phase_processing import ReturnPhaseProcessingTest

        fixture = load_fixture("frozen_email/economy_payload.json")
        push = notifier.render_pushplus_sections(deepcopy(fixture))
        texts = (notifier.render_email(deepcopy(fixture))[1], notifier.prepare_push_render(push).content,
                 notifier.render_detail_html(deepcopy(fixture)))
        self.assertEqual([(len(b), hashlib.sha256(b).hexdigest()) for b in
                          (text.encode("utf-8") for text in texts)], [
            (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        ])
        scenarios = load_fixture("form_normalization_baseline_v1.json")["scenarios"]
        self.assertEqual(len(scenarios), 11)
        for name, case in scenarios.items():
            for page in ("quick", "full"):
                data = form_fields(case["form_input"])
                data["form_page"] = page
                normalized = main.normalize_subscription(web_form.build_subscription(data))
                self.assertEqual(normalized, case["normalized_subscription"], (name, page))
                values = form_structure.subscription_to_form_values(normalized)
                self.assertEqual(main.normalize_subscription(web_form.build_subscription(form_fields(values))),
                                 normalized, (name, page))

        suite = unittest.TestSuite([
            ReturnPhaseProcessingTest("test_normal_roundtrip_baseline"),
            RequestCacheTest("test_cached_fetch_reports_fresh_then_cache_without_changing_payload"),
        ])
        result = suite.run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (2, [], [], []))
