"""Physical request limits, provider exhaustion and source-local circuit breaking."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests
from werkzeug.datastructures import MultiDict

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import api_usage
import collection_ledger
from collection_plan import CollectionPlan
import config_loader
import form_structure
import log_utils
import main
import notifier
import observations_store
import plan_tracker
from project_time import SHANGHAI_TZ
import request_cache
from sources import serpapi_source
from sources.aggregator import FlightAggregator
from sources.serpapi_source import SerpAPISource
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
FIXED_NOW = datetime(2026, 9, 30, 12)
DAY = "2026-10-01"
SECRET_KEY = "serp-live-secret-r101-canary"
BUDGET = {"serpapi": {"monthly": 250, "reserve": 30}}
PACK = {"juhe": {"packs": [{"added": 100}], "reserve": 20}}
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
    "quota_policy.py": (8899, "ae50bb4bc56079044f94ccc95880e299fd363e6a0db885f8f3d53f6f5bc997aa"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
    "collection_plan.py": (40824, "8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e"),
    "price_calendar.py": (32579, "ed826b625b120144faae40c360e883ab6ae09037025a87ed8551ca8124161c00"),
    "delivery_receipts.py": (38699, "260065acb26a2ddab85e62cff920c1040c73df5314a2c1a6d08dbff10d74e15f"),
    "main.py": (201186, "dbf4eedff534dedc1ac4d0656c50063c466edd64b46db259b6f135c8678099e1"),
    "notifier.py": (682808, "f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717"),
    "sources/aggregator.py": (70588, "f1620e556c8103cb55f39f08f6c4cb3fb8663910d319f8ad81f0e17332c3841e"),
    "sources/juhe_source.py": (21312, "1969a55d15947c31edac73134735e18727bdb3a89b06f8aa9797beaa5b6eff3d"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
}
ENDINGS = {
    "request_cache.py": 1,
    "sources/serpapi_source.py": 1,
    "collection_ledger.py": 1,
    "quota_policy.py": 1,
    "api_usage.py": 1,
    "collection_plan.py": 1,
    "main.py": 1,
    "delivery_receipts.py": 1,
    "notifier.py": 18,
    "analyzer.py": 7,
    "web_form.py": 1,
    "subscription_repository.py": 1,
    "sources/aggregator.py": 1,
    "sources/juhe_source.py": 1
}
LOCKS = {
    "request_cache.py": {
        "_fresh": "f2bff788ce50d64c78e29d77bc38989779881d81ccdc34652e767d78d6710655",
        "_is_retryable_source_io_error": "cea99f9bfba80fd19c2ede890822330eae9d480a021b1f234f864c8e498d01d3",
        "_redact_error_text": "53269beb15a81b5e69c2dd2ef15fd1f2b0f14cb837bce7aa626ade00210044db",
        "_redact_exception_path": "8479837b3e4596414629ea444c229e617334bad768ef9b9c78f4dd478de920d3",
        "record_planned_source_skip": "19cee921c8c274ef0201ff1f48973d72cccb98e8d7390c90e65ee3a2a9eb553f",
        "_store_round_only_result": "76ccc870ae39f30a40df6eeeab85e85338d2d760b258b0154a7d59754085846c",
        "_archive_listing_result": "d01b94dd210bfaca1dfc43fe8cc86bea75a4b53306fd1e319891ed952e963350",
        "_read_persistent_payload": "9d157743177cdb39ef0125cf82f7f5404083001b065c07abb7cfe3e001d78a15",
        "_read_persistent": "9fc75ab4387f1dcb46d115b8183c9326a3989579b6f2579f9dc1f696f422c53b",
        "_quota_failure_reason": "574f84b3d57d3f2659aef33bcd525c36c5c70de1f920c50ca04c5e65ee46d47b"
    },
    "sources/serpapi_source.py": {
        "_serpapi_travel_class": "254b103c62efef8ce03fad7b3ad2540d396d482fd9e622b2b180d63ab65ae590",
        "parse_google_flights": "38055fab5032822b5b7480b13e39931807fad1660968a5b1a2f3f5333238675d",
        "SerpAPISource.preflight_skip": "87ab2ea214436466b61250ae5d18b56596d17b97a810375540cf5bb19fd5380f"
    },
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
        "_round_trip_combo_tags": "65520009a2ed49aea80a7d53d40861f1611a98546ae0581e7fb60805bdfccf63"
    },
    "main.py": {
        "_notification_tcurve": "fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a",
        "_notification_forecast": "c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f",
        "_notification_provenance_context": "0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba",
        "_process_scheduled_subscription": "62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7",
        "load_file_subscriptions": "0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390"
    },
    "web_form.py": {
        "build_subscription": "2ba7ea206f41d53c0d0d8686be8fcd3c9b81783b5a07bdcb01536af2bcf0e5be"
    }
}


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW.replace(tzinfo=SHANGHAI_TZ).astimezone(tz) if tz else FIXED_NOW


def offers(origin="PVG"):
    return {"best_flights": [
        {"price": 1800 + n, "total_duration": 150, "flights": [{
            "flight_number": f"MU{500 + n}", "airline": "China Eastern", "duration": 150,
            "departure_airport": {"id": origin, "time": DAY + " 09:00"},
            "arrival_airport": {"id": "KIX", "time": DAY + " 12:30"},
        }]} for n in range(13)
    ]}


def healthy_juhe():
    flight = dict(price=900, flight_combo="MU510", cabin_class="economy")
    return SimpleNamespace(name="juhe", fetch=Mock(return_value={
        "source": "juhe", "source_status": "success", "flights": [flight], "raw": {},
    }))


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
        self.enterContext(patch("requests.sessions.Session.send", side_effect=AssertionError("requests")))
        # Older collection fixtures may have installed a minimal httpx stub.
        if not hasattr(sys.modules.get("httpx"), "Client"):
            self.enterContext(patch.dict(sys.modules))
            sys.modules.pop("httpx", None)
        for target in ("httpx.Client.send", "httpx.AsyncClient.send"):
            self.enterContext(patch(target, side_effect=AssertionError(target)))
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
        request_cache.reset_for_tests(root / "cache")
        self.addCleanup(request_cache.reset_for_tests, None)
        for module in (api_usage, request_cache):
            self.enterContext(patch.object(module, "datetime", FixedDateTime))


class RetryQuotaContracts(OfflineCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(serpapi_source, "resolve_serpapi_key", return_value=(SECRET_KEY, "test")))
        self.search = Mock()
        self.enterContext(patch.dict(sys.modules, {"serpapi": SimpleNamespace(GoogleSearch=self.search)}))
        self.sleep = self.enterContext(patch.object(request_cache.time, "sleep"))

    def begin(self, name, replies, used=0, packs=False):
        root = self.root / name
        root.mkdir()
        request_cache.reset_for_tests(root / "cache")
        self.db = root / "observations.sqlite3"
        self.usage = root / "usage.json"
        self.budget = {**BUDGET, **PACK} if packs else BUDGET
        self.round_id = name
        api_usage.initialize_usage_ledger(self.usage)
        if used:
            counts = {"serpapi": used}
            if packs:
                counts["juhe"] = 95
            api_usage.record_actual_requests(counts, path=self.usage, round_id="earlier")
        self.start(name)
        self.search.reset_mock()
        self.search.return_value.get_dict.side_effect = replies
        self.sleep.reset_mock()

    def start(self, name):
        request_cache.start_request_cache_round(
            name, track_usage=True, usage_path=self.usage, quota_budgets=self.budget,
        )

    def usage_month(self):
        return api_usage.usage_snapshot(api_usage.load_usage_strict(self.usage))["month"]

    def fetch(self, origin="PVG", day=DAY, fresh=True):
        return request_cache.cached_fetch(
            SerpAPISource(), origin, "KIX", day, cabin_class="business",
            force_fresh=fresh, persist=not fresh, include_cache_details=True,
        )

    def plan(self, pairs, juhe=None):
        observations_store.set_current_round(self.round_id, self.db)
        collection_ledger.init_collection_ledger(self.db)
        plan = CollectionPlan()
        for origin, dest, day in pairs:
            plan.add_request(SerpAPISource(), origin, dest, day, cabin_class="business", force_fresh=True)
        if juhe:
            plan.add_request(juhe, "PVG", "PEK", DAY, cabin_class="economy", force_fresh=True)
        plan.log_summary(quota_budgets=self.budget, usage_snapshot=api_usage.usage_snapshot(read(self.usage)))
        self.assertFalse(plan._quota_protected_keys)
        request_cache.activate_collection_plan(plan.request_keys)
        return plan

    def cells(self):
        with observations_store.managed_observation_connection(self.db) as conn:
            return conn.execute(
                "SELECT execution_status, skip_reason_code, quota_status FROM collection_cells "
                "WHERE source='serpapi' AND round_id=? ORDER BY id", (self.round_id,),
            ).fetchall()

    def assert_calls(self, count):
        self.assertEqual(self.search.call_count, count)
        self.assertEqual(self.search.return_value.get_dict.call_count, count)

    def test_g01_retry_checks_live_monthly_quota_ceiling_and_never_exceeds_usable_limit(self):
        timeout = requests.exceptions.ReadTimeout
        self.begin("r101-g01-cap", [timeout("read timed out"), offers()], used=219)
        result, _, _ = self.fetch()
        self.assert_calls(1)
        self.sleep.assert_not_called()
        self.assertEqual(self.usage_month(), {"serpapi": 220})
        self.assertEqual(api_usage.round_actual_counts(read(self.usage), self.round_id), {"serpapi": 1})
        self.assertEqual((result["source_status"], result["retry_count"]), ("failed", 0))
        for token in ("月度配额保护", "本月已用=220", "可用上限=220"):
            self.assertIn(token, result["retry_skipped_reason"])
        self.assertEqual(request_cache.get_request_cache_stats()["retries"], 0)
        self.assertEqual(request_cache._source_circuit_breakers, {})
        request_cache.print_request_cache_stats()
        self.assertRegex(self.output.getvalue(), r"\[配额恒等式\].*一致=True")

        self.begin("r101-g01-room", [timeout("read timed out"), offers()], used=218)
        result, _, _ = self.fetch()
        self.assert_calls(2)
        self.sleep.assert_called_once()
        self.assertEqual((result["source_status"], result["retry_count"]), ("success", 1))
        self.assertNotIn("retry_skipped_reason", result)
        self.assertEqual(self.usage_month(), {"serpapi": 220})

    def test_g02_collection_plan_and_ledger_enforce_runtime_quota_after_retry_while_preserving_cache_and_pack_semantics(self):
        second = "2026-10-02"
        self.begin("r101-g02", [requests.exceptions.ConnectTimeout(), offers(), offers()], used=218, packs=True)
        plan = self.plan([("PVG", "KIX", DAY), ("PVG", "KIX", second)])
        self.assertEqual(plan.unique_count, 2)
        report = plan.execute()
        self.assert_calls(2)
        self.assertEqual([call.args[0]["outbound_date"] for call in self.search.call_args_list], [DAY, DAY])
        self.assertEqual(self.usage_month(), {"serpapi": 220, "juhe": 95})
        self.assertFalse(report.ledger_degraded)
        first, skipped = report.outcomes
        self.assertEqual(first.result["source_status"], "success")
        self.assertEqual(skipped.result["source_status"], "skipped_quota_protection")
        self.assertEqual(skipped.cache_status, "skipped")
        self.assertEqual(skipped.result["collection_state"], "quota_protected")
        self.assertEqual(skipped.result["collection_label"], "配额保护跳过")
        expected = ("skipped", "quota", "protected")
        self.assertEqual((skipped.execution_status, skipped.skip_reason_code, skipped.quota_status), expected)
        self.assertEqual(self.cells(), [("success", None, None), expected])
        self.assertEqual((report.actual_requests, report.retries, report.source_skips), (2, 1, 1))
        self.assertEqual(report.actual_requests - report.retries + report.cache_hits + report.panel_reused
                         + report.source_skips + report.conditional_skipped, plan.unique_count)
        request_cache.print_request_cache_stats()
        output = self.output.getvalue()
        self.assertIn("计划恒等式=True", output)
        self.assertIn("恒等式成立=True", output)
        self.assertRegex(output, r"\[配额恒等式\].*一致=True")
        for day in (DAY, second):
            self.assertEqual(self.fetch(day=day)[2], "in_round_cache")
        self.assert_calls(2)
        request_cache.deactivate_collection_plan()
        self.start("r101-g02-next")
        request_cache._request_cache.clear()
        cached, _, reuse = self.fetch(fresh=False)
        self.assertIn(reuse, ("persistent_cache", "panel"))
        self.assertEqual(len(cached["flights"]), 13)
        self.assert_calls(2)
        juhe = healthy_juhe()
        result = request_cache.cached_fetch(juhe, "PVG", "PEK", DAY, force_fresh=True)
        self.assertEqual(result["source_status"], "success")
        juhe.fetch.assert_called_once()
        self.assertEqual(self.usage_month(), {"serpapi": 220, "juhe": 96})

    def test_g03_serpapi_json_quota_exhaustion_trips_process_circuit_breaker_and_sanitizes_credentials(self):
        errors = [
            {"error": "Your account has run out of searches.",
             "search_parameters": {"api_key": SECRET_KEY, "engine": "google_flights"}},
            {"error": f"Monthly search limit exceeded for key={SECRET_KEY}"},
            {"error": "Account out of credits / quota exceeded", "serp_api_key": SECRET_KEY},
        ]
        for index, error in enumerate(errors):
            original = deepcopy(error)
            self.begin(f"r101-g03-{index}", [error, offers(), offers()])
            juhe = healthy_juhe()
            plan = self.plan([("PVG", "KIX", DAY), ("SHA", "KIX", DAY), ("PVG", "NRT", DAY)], juhe)
            path = log_utils.start_round_log_archive(self.round_id, root_dir=self.root / self.round_id, now=FIXED_NOW)
            try:
                report = plan.execute()
                results = [row.result for row in report.outcomes]
                self.assertEqual([r["source_status"] for r in results], [
                    "failed_quota", "skipped_source_disabled", "skipped_source_disabled", "success",
                ])
                self.assertIn("serpapi", request_cache._source_circuit_breakers)
                self.assertEqual(report.retries, 0)
                self.assertFalse(report.ledger_degraded)
                self.assertEqual(self.cells(), [("failed", None, "exhausted"),
                                                ("skipped", "source_disabled", None),
                                                ("skipped", "source_disabled", None)])
                juhe.fetch.assert_called_once()
                self.assertEqual(results[0]["quota_code"], "serpapi_quota_exhausted")
                self.assertEqual(error, original)
                self.start("r101-g03-next")
                results.append(self.fetch("HGH")[0])
                self.assertEqual(results[-1]["source_status"], "skipped_source_disabled")
                self.assert_calls(1)
                self.assertEqual(self.usage_month()["serpapi"], 1)
                self.assertNotIn(SECRET_KEY, json.dumps(results))
            finally:
                log_utils.end_round_log_archive()
            archive = path.read_text(encoding="utf-8")
            self.assertIn("[源响应证据] 源=serpapi", archive)
            self.assertNotIn(SECRET_KEY, archive)
            self.assertNotIn(SECRET_KEY, self.output.getvalue())

    def test_g04_serpapi_http_error_quota_responses_trip_circuit_breaker_while_non_quota_http_errors_do_not(self):
        cases = [
            (429, {"error": "Your account has run out of searches.", "api_key": SECRET_KEY}, True),
            (402, {"error": "Insufficient credits / plan limit reached"}, True),
            (403, "API quota exceeded for api_key=serp-http-secret", True),
            (500, "Internal Server Error", False), (502, "Bad Gateway", False),
            (503, "Service Unavailable", False), (504, "Gateway Timeout", False),
            (401, "Unauthorized: Invalid API key", False), (429, "", False), (429, "Too Many Requests", False),
        ]
        for index, (code, body, exhausted) in enumerate(cases):
            response = requests.Response()
            response.status_code = code
            response.encoding = "utf-8"
            response._content = (json.dumps(body) if isinstance(body, dict) else body).encode("utf-8")
            error = requests.exceptions.HTTPError(f"HTTP {code} api_key={SECRET_KEY}", response=response)
            self.begin(f"r101-g04-{index}", [error, offers("SHA")])
            result = self.fetch()[0]
            self.assert_calls(1)
            self.sleep.assert_not_called()
            self.assertEqual(result["source_status"], "failed_quota" if exhausted else "failed", body)
            breakers = request_cache._source_circuit_breakers
            if exhausted:
                self.assertEqual(set(breakers), {"serpapi"})
                self.assertEqual((result["error_code"], result["quota_code"]), (code, str(code)))
            else:
                self.assertEqual(breakers, {})
            following = self.fetch("SHA")[0]
            self.assertEqual(following["source_status"], "skipped_source_disabled" if exhausted else "success")
            self.assert_calls(1 if exhausted else 2)
            for secret in (SECRET_KEY, "serp-http-secret"):
                self.assertNotIn(secret, json.dumps([result, following, breakers]) + self.output.getvalue())

    def test_g05_ordinary_timeouts_and_non_quota_json_errors_never_false_trip_serpapi_circuit_breaker(self):
        errors = requests.exceptions
        network = [errors.ReadTimeout, errors.ConnectTimeout, errors.Timeout, TimeoutError, errors.ConnectionError]
        messages = ["Request timed out while waiting for upstream.", "Execution time limit exceeded",
                    "504 Gateway Timeout", "Invalid API key.", "Google hasn't returned any results for this query."]
        for index, problem in enumerate(network + messages):
            if isinstance(problem, str):
                replies = [{"error": problem}]
            else:
                replies = [problem("network unavailable"), problem("network unavailable")]
            self.begin(f"r101-g05-{index}", [*replies, offers("SHA")], used=10)
            result, status, _ = self.fetch()
            self.assertEqual(result["source_status"], "failed")
            self.assert_calls(len(replies))
            classified = collection_ledger.classify_collection_result(result, cache_status=status)
            self.assertIsNone(classified["quota_status"])
            self.assertEqual(request_cache._source_circuit_breakers, {})
            other = self.fetch("SHA")[0]
            self.assert_calls(len(replies) + 1)
            self.assertEqual(other["source_status"], "success")
            self.assertEqual(len(other["flights"]), 13)
            self.assertTrue(all(item["cabin_class"] == "business" for item in other["flights"]))
            self.assertEqual(request_cache._source_circuit_breakers, {})
        classify = getattr(serpapi_source, "_is_serpapi_quota_error", None)
        self.assertTrue(callable(classify))
        for message in messages:
            self.assertIs(classify(message), False)

    def test_g06_multi_airport_degradation_and_unpersisted_usage_lock_timeout_still_enforce_retry_ceiling(self):
        self.begin("r101-g06-matrix", [{"error": "No searches left", "api_key": SECRET_KEY}, offers("SHA")])
        matrix = main.collect_for_airport_matrix(
            FlightAggregator([SerpAPISource()], []), ["PVG", "SHA"], ["KIX"], DAY, cabin_classes=["business"],
        )
        self.assert_calls(1)
        self.assertEqual(self.search.call_args.args[0]["api_key"], SECRET_KEY)
        self.assertEqual([(row["origin_airport"], row["source_status"]) for row in matrix["fetch_evidence_units"]
                          if row["source"] == "serpapi"],
                         [("PVG", "failed_quota"), ("SHA", "skipped_source_disabled")])
        self.assertIs(matrix["source_stats"]["_airport_coverage"]["outbound"]["complete"], False)
        storage.init_db()
        route = dict(origin="PVG", destination="KIX", depart_date=DAY, subscription_id="r101",
                     round_trip=False, collected_at=FIXED_NOW.isoformat(), route_type="international")
        payload = notifier.build_notification_payload(
            dict(matrix, all_flights=matrix["flights"]), route_info=route, source_stats=matrix["source_stats"],
        )
        self.assertIn(payload["push_type"], {"数据源受限", "数据不完整"})
        self.assertIs(notifier.persist_notification_payload(payload), False)
        push = notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content
        for text in (json.dumps(payload, ensure_ascii=False), notifier.render_email(deepcopy(payload))[1],
                     notifier.render_detail_html(deepcopy(payload)), push):
            self.assertTrue(text)
            self.assertNotIn(SECRET_KEY, text)

        self.begin("r101-g06-lock", [requests.exceptions.ReadTimeout(), offers()], used=219)
        with patch.object(api_usage, "record_actual_requests", side_effect=api_usage.UsageLockTimeout("busy")) as write:
            result = self.fetch()[0]
        write.assert_called_once()
        self.assert_calls(1)
        self.sleep.assert_not_called()
        self.assertEqual(self.usage_month(), {"serpapi": 219})
        self.assertEqual(request_cache.get_request_cache_stats()["by_source"]["serpapi"]["actual"], 1)
        self.assertEqual((result["source_status"], result["retry_count"]), ("failed", 0))
        self.assertIn("本月已用=220", result["retry_skipped_reason"])
        self.assertEqual(request_cache._source_circuit_breakers, {})


class IndependentGuards(OfflineCase):
    def run_checks(self, *checks):
        result = unittest.TestSuite(checks).run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (len(checks), [], [], []))

    def test_g07_scoped_protected_modules_eof_ast_no_live_api_sqlite_and_archive_mutants_hold(self):
        from test_email_no_live_api_sink import EmailNoLiveApiSinkContractTest
        from test_pushplus_no_live_api_sink import PushPlusNoLiveStaticContractTest
        from test_sqlite_connection_lifecycle import SqliteConnectionLifecycleContractTest

        from tests.test_archive_failure_ordering import _mutated_function

        self.assertEqual(len(PROTECTED), 35)
        self.assertEqual(len(ENDINGS), 14)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        self.assertEqual(sum(map(len, LOCKS.values())), 31)
        for name, locks in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            for fn, expected in locks.items():
                node = tree
                for part in fn.split("."):
                    node, = [n for n in node.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
                             and n.name == part]
                segment = ast.get_source_segment(source, node)
                self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), expected, fn)
        for kind in ("exception_order", "quota_order", "public_order", "swallow", "persistent_gate"):
            mutant, evidence = _mutated_function(kind)
            self.assertTrue(callable(mutant))
            self.assertEqual(evidence, {"matches": 1, "changed": True, "compiled": True})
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
