"""R96: a skipped date is neither a failed search nor an empty quote."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date, datetime, timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import httpx
from werkzeug.datastructures import MultiDict

import analyzer
import api_usage
import collection_plan
import config_loader
import form_structure
import main
import notifier
import observations_store as obs
import plan_tracker
import price_calendar as calendar
from project_time import SHANGHAI_TZ
import request_cache as cache
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
NOW = datetime(2026, 9, 30, 16, tzinfo=SHANGHAI_TZ)
DAY, NEXT, THIRD, FOURTH = DAYS = ("2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08")
OD = ("PVG", "PEK")
ROUTE = "-".join(OD)
SKIP_FIELDS = {"source_status", "skip_reason", "skipped_reason", "collection_state", "last_skip_at"}
ROW_KEYS = set(
    "date weekday min_price airline sample_n sources observed_at last_attempt_at last_success_at "
    "stale_after round_id error_type status status_text eligible_for_recommendation historical_reference "
    "selected lowest scope label value".split()
)
PROTECTED = {'sources/aggregator.py': (68214, '3ee9fa95fecd10ffb00f40d5ad36c5231245e6a5d5b944b82327fd1778cfa6ad'),
 'sources/fare_rules.py': (3669, 'c7b0da8c0054b01019af3088fb8630949edccbc2490955fdb65dece6738af916'),
 'sources/juhe_source.py': (21312, '1969a55d15947c31edac73134735e18727bdb3a89b06f8aa9797beaa5b6eff3d'),
 'analyzer.py': (585242, 'b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae'),
 'collector.py': (20050, 'f77a1e1b534781eabf005f6c8cba602933de795ab90f50384e0d97a49dee030b'),
 'main.py': (201186, 'dbf4eedff534dedc1ac4d0656c50063c466edd64b46db259b6f135c8678099e1'),
 'web_form.py': (133576, 'ce6dd0b620208cef3c18a8f9ac18c4d14fe1a06775ebbc17b84724bdb36d5aff'),
 'form_structure.py': (56268, '3488a7b3a3e845273fa437d95b6358aea8403fad3051730eb43354bd06ca7e59'),
 'form_pages.py': (77998, 'f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02'),
 'form_concepts.py': (37206, 'cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6'),
 'subscription_repository.py': (13893, '504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d'),
 'subscription_preflight.py': (5492, 'e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6'),
 'pushplus_sections.py': (7095, 'abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2'),
 'domestic_fare_rules.py': (8262, '73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44'),
 'price_estimator.py': (24491, '9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f'),
 'pricing.py': (5055, 'fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390'),
 'email_notifier.py': (12567, '9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89'),
 'delivery_receipts.py': (38699, '260065acb26a2ddab85e62cff920c1040c73df5314a2c1a6d08dbff10d74e15f'),
 'detail_access.py': (2111, 'bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01'),
 'notification_config.py': (1941, 'df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452'),
 'api_usage.py': (28180, '2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b'),
 'atomic_json_store.py': (11481, '1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71'),
 'cabin_allocation.py': (7001, '4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc'),
 'companion_constraints.py': (3037, 'a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b'),
 'config_loader.py': (8088, '198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0'),
 'constraint_fingerprint.py': (11459, 'b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9'),
 'constraint_summary.py': (3595, 'ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b'),
 'mixed_cabin.py': (12079, 'cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2'),
 'plan_tracker.py': (47076, 'b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11'),
 'runtime_backup.py': (47264, '9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb'),
 'runtime_restore.py': (37529, 'd966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1'),
 'storage.py': (47792, '551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3'),
 'test_same_day_business_mode.py': (77107, '066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd'),
 'tests/fixtures/form_normalization_baseline_v1.json': (180179,
                                                        '88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9'),
 'tests/fixtures/frozen_email/economy_payload.json': (168149, '85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b'),
 'notifier.py': (682808, 'f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717'),
 'sources/duffel_source.py': (15317, '9a3504bbd74012a6c67cd1dfdba9a618177f5a0766c9f1813b1bfed08f8a6ac8'),
 'collection_plan.py': (40824, '8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e'),
 'collection_ledger.py': (22067, '2a09cc450aac2205e1963c83d93446f4570b2a0dde76dd9508dbf63b496de99e'),
 'observations_store.py': (19506, '64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6'),
 'tests/test_calendar_timestamp_evidence.py': (16520, '99e8b9d97586f89f9a68bfbb5daaa460fbbd4f6e8be0e09de5b95fd090032dfb'),
 'request_cache.py': (57721, 'fe288a274ffab1200beff4bd886fa050ff5a90b5ec4b14ab79e52edb822e4195'),
 'tests/test_calendar_lowest_scope.py': (11801, 'cf7807e05bb78f96f52c9e105ba2106a03e164109b747870d982081ca3dfc2c3'),
 'tests/test_calendar_price_finiteness.py': (12383, 'ebc174165b56f6f98999ba9eb3757e5491e1e19f8b3e732050bd54652cc57b68'),
 'test_price_calendar_freshness.py': (13674, 'bc0d7d824bdc11c5db0b865f3f308a9720ea33c2f37091545243906566d95411')}
ENDINGS = {'analyzer.py': 7,
 'delivery_receipts.py': 1,
 'detail_access.py': 1,
 'form_pages.py': 1,
 'form_structure.py': 1,
 'main.py': 1,
 'notifier.py': 18,
 'runtime_backup.py': 1,
 'subscription_repository.py': 1,
 'web_form.py': 1,
 'sources/duffel_source.py': 1,
 'request_cache.py': 1,
 'price_calendar.py': 1}
SCOPES = {'price_calendar.py': {'calendar_record_is_eligible': '5e051ea2974d6bad27f57e7486202e20f784fe91fee5d3893a17fa7c7fab2127',
                       '_query_dates': '822fc725cf8ca34e8a4b5962c0d4f920092fd1da0e579d545479f425e8c68bac',
                       '_valid_price': 'a7823b9900997190ce226b370f6cebf49ee3594f8af9a0ccdf5a25539996733e',
                       'analyze_date_savings': '4ce07fe93efd73f8aa29ea617c9622d7e6035a5936115aee6dfc4c276ee667ba',
                       'analyze_weekday_pattern': '5a6ba5c0c6b520b110b93eaa5168a6c77e24bc256fe5914dfbeaace61ea1fc03',
                       'calendar_rows': '75abb9b55f5b9e0307cb6d2c25b59a62c7f981198b1062b773f4e08bfec62449',
                       'calendar_price_on_date': '08f126d2098a587cfbbca5f182823a195ecec5e9e6b391e07c1b919ade3b54eb',
                       'roundtrip_calendar_rows': '64fd69e00b67d94944158de518076f48c373888d72a84520b66924604432d7c6',
                       'analyze_row_savings': '0c6d6351ac5f6f06729b113f439e004add0ef82c0cbde5031a4a94308362df60'},
 'request_cache.py': {'record_planned_source_skip': 'd466de20ee2623975a0c9b5d87ecfa10694a92c4d13b2534ed6d738b9a831def',
                      'cached_fetch': '053481df45d59621ae049419865be7f695893ff924d1cd6410cdab0fd3405618'},
 'collection_plan.py': {'_calendar_dates': 'f8f0a3dd8256c13dc2191badee65c295ad7b0b7840622a13142f6fd0bece8246',
                        'build_collection_plan': 'bbc477ec937db5c1365f801994b0818281278e09a6350d23d113990e7ef08e2c'}}


def form_fields(values):
    result = MultiDict()
    for key, value in values.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                result.add(key, "true" if item is True else str(item))
    return result


class Source:
    name = "juhe"
    route_type = "domestic"

    def __init__(self):
        self.calls = []
        self.responses = {}
        self.preflight = {}

    def preflight_skip(self, origin, dest, day, cabin_class):
        return self.preflight.get(day)

    def fetch(self, origin, dest, day, cabin_class):
        self.calls.append(day)
        response = self.responses.get(day)
        if isinstance(response, Exception):
            raise response
        if response is not None:
            return deepcopy(response)
        flight = {
            "flight_combo": "MU501", "airline": "China Eastern", "price": 900,
            "currency": "CNY", "source": self.name, "data_source": self.name,
            "cabin_class": cabin_class, "stops": 0, "total_duration_min": 150,
            "departure_airport": origin, "arrival_airport": dest,
            "departure_date": day, "departure_time": "13:00", "arrival_time": "15:30",
            "segments": [{"flight_no": "MU501", "airline": "China Eastern",
                          "dep_airport": origin, "arr_airport": dest,
                          "dep_time": day + " 13:00", "arr_time": day + " 15:30",
                          "duration_min": 150}],
            "layovers": [], "collected_at": NOW.isoformat(),
        }
        return {"flights": [flight], "source_status": "success", "source": self.name, "raw": {}}


class CalendarSkipContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        denied = AssertionError("R96 offline")
        self.network = [self.enterContext(patch.object(socket.socket, "connect", side_effect=denied))]
        modules = (httpx, getattr(main, "httpx", None), getattr(notifier, "httpx", None))
        for module in {id(m): m for m in modules if m is not None}.values():
            for attr in ("request", "get", "post", "put", "delete", "patch"):
                self.network.append(self.enterContext(patch.object(module, attr, create=True, side_effect=denied)))
            for name in ("Client", "AsyncClient"):
                client = getattr(module, name, None)
                if client is not None and hasattr(client, "send"):
                    self.network.append(self.enterContext(patch.object(client, "send", create=True, side_effect=denied)))
        for module, key, path in (
            (calendar, "DEFAULT_DATA_DIR", "calendar"), (storage, "DB_PATH", "prices.db"),
            (config_loader, "RUNTIME_CONFIG_PATH", "absent.yaml"), (api_usage, "DEFAULT_USAGE_PATH", "usage.json"),
            (plan_tracker, "DEFAULT_DATA_DIR", "plans"), (plan_tracker, "DEFAULT_FEEDBACK_PATH", "feedback.json"),
            (web_form, "SUBSCRIPTIONS_PATH", "subscriptions.json"),
        ):
            self.enterContext(patch.object(module, key, self.root / path))
        for module in (collection_plan, calendar):
            self.enterContext(patch.object(module, "shanghai_today", return_value=NOW.date()))
        self.enterContext(patch.object(calendar, "_shanghai_now", return_value=NOW))
        for module in (cache, collection_plan, calendar):
            self.enterContext(patch.object(module, "safe_log"))
        self.enterContext(patch.object(cache, "append_round_evidence"))
        self.source = Source()
        cache.reset_for_tests(self.root / "cache")
        self.addCleanup(cache.reset_for_tests, None)
        db = self.root / "observations.sqlite3"
        obs.init_observations_db(db)
        cache.start_request_cache_round("r96")
        obs.set_current_round("r96", db)

    def tearDown(self):
        for call in self.network:
            call.assert_not_called()

    def update(self, *days):
        with patch.object(calendar, "_query_dates", return_value=[date.fromisoformat(d) for d in days]):
            calendar.update_calendar(ROUTE, *OD, DAY, self.source, sleep_seconds=0, round_id="r96")
        return calendar.load_calendar(ROUTE)

    def panel_only(self, *days):
        keys = {cache.cache_key(self.source, *OD, d) for d in days}
        cache.activate_collection_plan(keys, panel_only_keys=keys)
        self.addCleanup(cache.deactivate_collection_plan)

    def test_g01_primary_only_plan_uncollected_calendar_dates_persist_as_skipped_not_empty(self):
        plan = collection_plan.build_collection_plan(
            subscriptions=[dict(origin=OD[0], destination=OD[1], depart_date=DAY, route_type="domestic")],
            source_builder=lambda *a, **kw: ([self.source], []),
            fresh_scope="primary_only", include_calendars=True,
        )
        cache.activate_collection_plan(plan.request_keys, panel_only_keys=plan.panel_only_keys)
        self.addCleanup(cache.deactivate_collection_plan)
        report = plan.execute()
        self.assertEqual(report.actual_requests, 1)
        calendar.update_calendar(ROUTE, *OD, DAY, self.source, sleep_seconds=0, round_id="r96")
        data = calendar.load_calendar(ROUTE)
        dates = data["dates"]
        self.assertEqual(self.source.calls, [DAY])
        self.assertEqual((dates[DAY]["status"], dates[DAY]["min_price"]), ("success", 900))
        self.assertIn(NEXT, dates)
        self.assertEqual(set(dates), {d.isoformat() for d in calendar._query_dates(DAY)})
        for key, row in dates.items():
            if key == DAY:
                continue
            self.assertEqual(row["status"], "skipped", key)
            self.assertEqual(row["source_status"], "skipped_panel_only")
            self.assertEqual(row["collection_state"], "panel_missing")
            self.assertEqual(row["skip_reason"], "今日未采")
            self.assertEqual(row["last_skip_at"], NOW.isoformat())
            self.assertEqual(row["round_id"], "r96")
            for field in ("updated_at", "last_attempt_at", "last_success_at", "stale_after"):
                self.assertIsNone(row.get(field))
        rows = calendar.calendar_rows(data, DAY)
        body = notifier._email_price_calendar_body({"price_calendar": {"scope": "oneway", "rows": rows}})
        self.assertIn("今日未采", body)
        self.assertNotIn("本次无报价", body)

    def test_g02_verified_supplier_empty_and_supplier_failure_stay_distinct_from_skipped(self):
        self.panel_only(NEXT)
        self.source.responses = {THIRD: {"flights": [], "source_status": "empty"},
                                 FOURTH: PermissionError(13, "offline")}
        dates = self.update(*DAYS)["dates"]
        self.assertEqual(tuple(dates[d]["status"] for d in DAYS), ("success", "skipped", "empty", "failed"))
        self.assertEqual(tuple(calendar._status_text(dates[d]) for d in DAYS),
                         ("", "今日未采", "本次无报价", "采集失败(PermissionError)"))
        self.assertEqual(self.source.calls, [DAY, THIRD, FOURTH, FOURTH])
        self.assertIsNone(dates[NEXT].get("last_attempt_at"))
        for d in (DAY, THIRD, FOURTH):
            self.assertEqual(dates[d]["last_attempt_at"], NOW.isoformat())
        self.assertIsNone(dates[THIRD]["error_type"])
        self.assertEqual(dates[FOURTH]["error_type"], "PermissionError")

    def test_g03_quota_protection_and_circuit_breaker_skips_never_masquerade_as_verified_empty(self):
        cache.record_planned_source_skip(self.source, *OD, DAY, reason="配额保护")
        cache._source_circuit_breakers[self.source.name] = "源熔断"
        self.source.preflight[THIRD] = {"source_status": "skipped_preflight", "skipped_reason": "前置条件"}
        dates = self.update(DAY, NEXT, THIRD)["dates"]
        self.assertEqual(self.source.calls, [])
        for d, code, reason in ((DAY, "skipped_quota_protection", "配额保护"),
                                (NEXT, "skipped_source_disabled", "源熔断"),
                                (THIRD, "skipped_preflight", "前置条件")):
            row = dates[d]
            self.assertEqual(row["status"], "skipped")
            self.assertEqual((row["source_status"], row["skip_reason"]), (code, reason))
            self.assertEqual(calendar._status_text(row), f"未采集({reason})")
            self.assertFalse(calendar.calendar_record_is_eligible(row))
            self.assertIsNone(row.get("last_attempt_at"))

    def test_g04_skipped_refresh_preserves_expired_historical_quote_without_renewing_timestamps_or_eligibility(self):
        t0 = NOW - timedelta(hours=8)
        original = dict(status="success", min_price=480, last_success_at=t0.isoformat(),
                        last_attempt_at=t0.isoformat(), updated_at=t0.isoformat(),
                        stale_after=(t0 + timedelta(hours=6)).isoformat(), error_type=None)
        calendar.save_calendar(ROUTE, {"dates": {NEXT: original}})
        self.panel_only(NEXT)
        data = self.update(NEXT)
        item = data["dates"][NEXT]
        self.assertEqual(item["status"], "skipped")
        self.assertEqual(item["last_skip_at"], NOW.isoformat())
        for field, value in original.items():
            if field != "status":
                self.assertEqual(item[field], value, field)
        self.assertFalse(calendar.calendar_record_is_eligible(item))
        self.assertEqual(self.source.calls, [])
        rows = calendar.calendar_rows(data, DAY)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["min_price"], 480)
        self.assertTrue(rows[0]["historical_reference"])
        self.assertFalse(rows[0]["lowest"])
        self.assertFalse(rows[0]["eligible_for_recommendation"])
        self.assertEqual(calendar.analyze_date_savings(data, DAY, 900), [])
        self.assertEqual(calendar.analyze_weekday_pattern(data, min_samples=1), {"data_insufficient": True})
        self.assertFalse(analyzer.build_price_hint_from_calendar(data)["has_data"])
        self.assertIsNone(calendar.calendar_price_on_date(data, NEXT))
        trips = calendar.roundtrip_calendar_rows(data, DAY, return_low=450, return_date=FOURTH)
        self.assertEqual(len(trips), 1)
        self.assertFalse(trips[0]["eligible_for_recommendation"])
        self.assertFalse(trips[0]["lowest"])
        self.assertEqual(calendar.analyze_row_savings(trips, DAY), [])
        for view in (rows, trips):
            result = analyzer.determine_push_type(900, analysis_result={"price_calendar": {"rows": view}})
            self.assertNotEqual(result["type"], "前后日期更便宜")

    def test_g05_state_transitions_from_skipped_to_success_empty_or_failed_clean_skip_metadata_and_keep_plan_reselection(self):
        # A skipped refresh can carry a previous quote whose TTL has not expired.
        previous = dict(status="skipped", source_status="skipped_panel_only",
                        collection_state="panel_missing", skip_reason="今日未采", skipped_reason="今日未采",
                        last_skip_at=NOW.isoformat(), min_price=480, last_success_at=NOW.isoformat(),
                        stale_after=(NOW + timedelta(hours=6)).isoformat())
        days = DAYS[:3]
        calendar.save_calendar(ROUTE, {"dates": {d: previous for d in days}})
        self.source.responses = {DAY: {"flights": [], "source_status": "empty"},
                                 NEXT: PermissionError(13, "offline")}
        with patch.object(calendar, "_query_dates", return_value=[date.fromisoformat(d) for d in days]):
            self.assertEqual(collection_plan._calendar_dates(DAY, *OD), list(days))
            dates = self.update(*days)["dates"]
            self.assertEqual(collection_plan._calendar_dates(DAY, *OD), [DAY, NEXT])
        self.assertEqual(self.source.calls, [DAY, NEXT, NEXT, THIRD])
        for d, expected in zip(days, ("empty", "failed", "success")):
            row = dates[d]
            self.assertEqual(row["status"], expected)
            self.assertTrue(SKIP_FIELDS.isdisjoint(row), d)
            self.assertEqual(row["last_attempt_at"], NOW.isoformat())
            self.assertEqual(row["updated_at"], NOW.isoformat())
            self.assertEqual(calendar.calendar_record_is_eligible(row), expected == "success")
        self.assertEqual(dates[NEXT]["error_type"], "PermissionError")
        self.assertEqual(dates[THIRD]["min_price"], 900)

    def test_g06_disk_normalization_idempotence_and_corrupt_or_legacy_skip_records(self):
        cases = [
            ({"status": "skipped", "min_price": 500, "stale_after": "bad"}, "今日未采"),
            ({"status": "skipped"}, "今日未采"),
            ({"source_status": " SKIPPED_CONDITIONAL "}, "未采集(skipped_conditional)"),
            ({"collection_state": " Panel_Missing "}, "今日未采"),
            ({"status": "?", "min_price": 0, "skipped_reason": "未启用"}, "未采集(未启用)"),
            ({"skip_reason": "今日未采"}, "今日未采"),
            ({"status": "skipped", "source_status": "skipped_panel_only", "skip_reason": "未授权"},
             "未采集(未授权)"),
        ]
        records = {f"2026-10-{i:02d}": record for i, (record, _) in enumerate(cases, 1)}
        original = deepcopy(records)
        calendar.save_calendar(ROUTE, {"dates": records})
        path = calendar.calendar_path(ROUTE)
        before = path.read_bytes()
        data = calendar.load_calendar(ROUTE)
        for d, (_, message) in zip(records, cases):
            row = calendar._normalized_calendar_record(records[d])
            self.assertEqual(row["status"], "skipped", d)
            self.assertEqual(calendar._status_text(row), message)
            self.assertEqual(row, calendar._normalized_calendar_record(row))
            self.assertEqual(data["dates"][d], row)
            self.assertFalse(calendar.calendar_record_is_eligible(row))
        rows = calendar.calendar_rows(data, DAY)
        self.assertEqual(len(rows), len(records))
        for row in rows:
            self.assertEqual(set(row), ROW_KEYS)
            self.assertFalse(row["lowest"])
        self.assertEqual(records, original)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(calendar._normalized_calendar_record({"min_price": 500})["status"], "success")
        self.assertEqual(calendar._normalized_calendar_record({"min_price": 500, "skip_reason": "旧"})["status"],
                         "success")
        self.assertEqual(calendar._normalized_calendar_record({})["status"], "empty")
        self.assertEqual(calendar.CALENDAR_STATUSES, {"success", "empty", "failed", "stale", "skipped"})

    def test_g07_untouched_protected_modules_eof_newlines_and_scoped_ast_locks_hold(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), sum(map(len, SCOPES.values()))), (45, 13, 13))
        for path, expected in PROTECTED.items():
            raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, path)
        for path, expected in ENDINGS.items():
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), expected, path)
        for path, expected in SCOPES.items():
            module = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
            for name, digest in expected.items():
                nodes = [n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == name]
                self.assertEqual(len(nodes), 1, name)
                raw = ast.dump(nodes[0]).encode("utf-8")
                self.assertEqual(hashlib.sha256(raw).hexdigest(), digest, name)

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_calendar_mutation_suites_stay_exact(self):
        fixture = json.loads((FIXTURES / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        push = notifier.render_pushplus_sections(deepcopy(fixture))
        texts = (notifier.render_email(deepcopy(fixture))[1], notifier.prepare_push_render(push).content,
                 notifier.render_detail_html(deepcopy(fixture)))
        self.assertEqual([(len(b), hashlib.sha256(b).hexdigest()) for b in
                          (text.encode("utf-8") for text in texts)], [
            (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        ])
        cases = json.loads((FIXTURES / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cases["scenarios"]), 11)
        for name, case in cases["scenarios"].items():
            for page in ("quick", "full"):
                data = form_fields(case["form_input"])
                data["form_page"] = page
                normalized = main.normalize_subscription(web_form.build_subscription(data))
                self.assertEqual(normalized, case["normalized_subscription"], (name, page))
                values = form_structure.subscription_to_form_values(normalized)
                self.assertEqual(main.normalize_subscription(web_form.build_subscription(form_fields(values))),
                                 normalized, (name, page))
        quotes = {"dates": {DAY: {"min_price": 900}, NEXT: {"min_price": 650}}}
        one = calendar.calendar_rows(quotes, DAY)
        trips = calendar.roundtrip_calendar_rows(quotes, DAY, return_low=450, return_date=FOURTH)
        for rows, expected in ((one, [900, 650]), (trips, [1350, 1100])):
            self.assertEqual([row["min_price"] for row in rows], expected)
            self.assertEqual([row["lowest"] for row in rows], [False, True])
        self.assertEqual([s["tip"] for s in calendar.analyze_date_savings(quotes, DAY, 900)],
                         ["推迟1天(2026-10-06 周二)出发，省¥250/单程"])
        self.assertEqual([s["tip"] for s in calendar.analyze_row_savings(trips, DAY)],
                         ["推迟1天(2026-10-06 周二)出发，省¥250/往返"])
