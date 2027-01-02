"""Offline Duffel offer parsing, cache accounting and enrichment boundaries."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime
from functools import wraps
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

from werkzeug.datastructures import MultiDict

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import analyzer
import api_usage
import collection_ledger
from collection_plan import CollectionPlan
import collector
import config_loader
import form_structure
import health_check
import main
import notifier
import observations_store
import plan_tracker
import request_cache
from sources import aggregator, duffel_source as duffel
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
DAY = "2026-10-01"
STAMP = "2026-09-30T12:00:00+08:00"
TOKEN = "r102-synthetic-canary"
FAILED = "失败（行李退改信息不可用）"
PROTECTED = {
    "request_cache.py": (57721, "fe288a274ffab1200beff4bd886fa050ff5a90b5ec4b14ab79e52edb822e4195"),
    "collection_ledger.py": (22067, "2a09cc450aac2205e1963c83d93446f4570b2a0dde76dd9508dbf63b496de99e"),
    "collection_plan.py": (40824, "8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e"),
    "sources/serpapi_source.py": (19543, "48e07f587f350e0961f49f60bb36ab45252c0ec9218f810055cfd83509edf0ba"),
    "sources/juhe_source.py": (21312, "1969a55d15947c31edac73134735e18727bdb3a89b06f8aa9797beaa5b6eff3d"),
    "sources/fare_rules.py": (3669, "c7b0da8c0054b01019af3088fb8630949edccbc2490955fdb65dece6738af916"),
    Path(health_check.__file__).name: (12560, "0508c262be0edc7cdab2cc1f07e29a479e3d97461462b37809f3fcc0f4540fbb"),
    "collector.py": (20050, "f77a1e1b534781eabf005f6c8cba602933de795ab90f50384e0d97a49dee030b"),
    "main.py": (201186, "dbf4eedff534dedc1ac4d0656c50063c466edd64b46db259b6f135c8678099e1"),
    "notifier.py": (682808, "f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717"),
    "analyzer.py": (585242, "b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae"),
    "web_form.py": (134272, "a283c2391841d8f6a4fc4593d8212d69509db3f67d55bd89dd29183575d6fc1a"),
    "subscription_repository.py": (13893, "504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "notification_config.py": (1941, "df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452"),
    "detail_access.py": (2111, "bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01"),
    "pushplus_sections.py": (7095, "abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (38699, "260065acb26a2ddab85e62cff920c1040c73df5314a2c1a6d08dbff10d74e15f"),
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
    "quota_policy.py": (8899, "ae50bb4bc56079044f94ccc95880e299fd363e6a0db885f8f3d53f6f5bc997aa"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "price_calendar.py": (32579, "ed826b625b120144faae40c360e883ab6ae09037025a87ed8551ca8124161c00"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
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
    "sources/juhe_source.py": 1,
    "sources/duffel_source.py": 1
}
LOCKS = {
    "sources/duffel_source.py": {
        "_duffel_positive_allowance": "5a7adbf9e62411543ea72a7327da001514c825a4e17df85b9746dc37c7a4fde4",
        "_parse_duffel_condition": "d87871c3b66a215b621d754725b35758946480dc796dd868449d6a01b76d1c60",
        "_format_time": "c3b5f45e6a7a99cd81cbb9c3399a2c8ea31a1b7fea93bc20c036a9d4eb00f7c4",
        "_layover_minutes": "921007616133ee71fb973b3ee39cec60ab551e68aca3c57c23387a7255dbef6c",
        "DuffelSource.__init__": "bd45ff5acc36f6640ecfbc1c7117bada05a1899866bdf9b577f979c8ebcb6e41",
        "DuffelSource._baggage_detail": "458f7b80a6ecfa8e92018cac280c151dcf11c466d4fce50a1efb50acfd3bec6a",
        "DuffelSource._weight_kg": "fdd7fa3642dc6079d99dcd6a091fd9da196031b6954ad9dbdcb6a7da7c8388b3"
    },
    "sources/aggregator.py": {
        "_aggregator_replay_cache_status": "f543caef18dc2253ac026f7e1dff75d9ae641e7a79a19f512b37f48ace1e3b19",
        "_unbound_baggage_copy": "81f0979d3cc803f0ea266e0e3f639cc7631cb7a80f5b92abcef79ea73fdc835b",
        "_mark_unbound_baggage": "6714ed714781d9afe1c598ad95d2ee06955a0ac15f9ba83c11c1cf8e0a5da773",
        "_merge_flight_fields": "43cadcab67d75cee2edc188e4a0337ea3dd337dfdec638116c14d81dafe28f43",
        "build_default_sources": "907c61109859ac242861f6a95efd7daeeee81a2bd167900d7a51df8ae6416099",
        "_validate_raw_empty_schema": "b6b22179e36c7f4fdf1ac227c80f039d988e7195531eff38bd3e1b39edde8f75",
        "FlightAggregator.collect": "9e88e527f1da0d8651729bb2a6ae5c94fa0c9e81a77a4f080d047d9444c9b920",
        "FlightAggregator.collect_from_outcomes": "a3966151d4066c5e05ca19febe8b499229fd0d2b8cc5b8ead91dad992babda32"
    },
    "notifier.py": {
        "build_notification_payload": "5db09e4d9d42c04def2766c544eb02f5fed5e24b2cfe0486a34b0c5d3ff14714",
        "render_email": "1dda41baa9b20b21fd14b3e703cafcd3b4e1cdbeb0150d617d7024f8ab217955",
        "render_detail_html": "cefe927d905e3f0cbe32c7f032dc2f81aa988e84a241eac70587175d86a539f6",
        "render_pushplus_sections": "75f4f4f448dc777f9e763dc8da6f638fd3da24d7cbe64db15791e4ec97b314a6"
    },
    "main.py": {
        "_notification_tcurve": "fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a",
        "_notification_forecast": "c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f",
        "_notification_provenance_context": "0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba",
        "_process_scheduled_subscription": "62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7",
        "load_file_subscriptions": "0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390"
    }
}


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 30, 12, tzinfo=tz)


def offer(combo="MU501", price="1500"):
    segment = {
        "marketing_carrier": {"iata_code": combo[:2], "name": "Airline " + combo[:2]},
        "marketing_carrier_flight_number": combo[2:],
        "origin": {"iata_code": "PVG"}, "destination": {"iata_code": "KIX"},
        "departing_at": DAY + "T10:00:00", "arriving_at": DAY + "T13:00:00",
        "duration": "PT3H", "passengers": [{"baggages": [{"type": "checked", "quantity": 1}]}],
    }
    term = {"allowed": True, "penalty_amount": "0", "penalty_currency": "CNY"}
    return {
        "id": combo, "total_amount": price, "total_currency": "CNY",
        "slices": [{"segments": [segment]}],
        "conditions": {"change_before_departure": term, "refund_before_departure": term},
    }


def invalid_offers():
    segment = offer()["slices"][0]["segments"][0]
    bad = [None, 12, "bad", {}, {"slices": offer()["slices"]}, {"total_amount": 1}]
    bad.extend(offer(price=v) for v in
               (None, "", "N/A", True, False, "0", "-50", "NaN", "Infinity"))
    bad.extend(dict(offer(), slices=v) for v in
               (None, [], 1, {}, [None], [{}], [{"segments": []}], [{"segments": 1}],
                [{"segments": [None]}], [{"segments": [segment, 3]}],
                [{"segments": [segment]}, None], [{"segments": [{}]}]))
    for k in ("origin", "destination", "marketing_carrier", "aircraft", "passengers"):
        bad.append(dict(offer(), slices=[{"segments": [{**segment, k: 1}]}]))
    bad.append(dict(offer(price=0), id=TOKEN))
    return bad


def primary(origin, cabin, source_name="juhe"):
    number = "MU501" if origin == "PVG" else "MU502"
    seg = dict(flight_no=number, airline="China Eastern", dep_airport=origin, arr_airport="KIX",
               dep_time=DAY + " 10:00", arr_time=DAY + " 13:00", duration_min=180)
    row = dict(flight_combo=number, price=800 if cabin == "economy" else 1800, currency="CNY",
               cabin_class=cabin, segments=[seg], airline=seg["airline"], source=source_name,
               data_source=source_name, total_duration_min=180, stops=0, collected_at=STAMP)
    return dict(source=source_name, source_status="success", flights=[row],
                collection_state="fresh", collected_at=STAMP)


def failure(message="timeout", status="failed"):
    return dict(flights=[], source_status=status, error=message + " Bearer " + TOKEN,
                error_type="TimeoutError", retry_count=2, errno=110, path="offers")


def contract(method):
    @wraps(method)
    def checked(self):
        try:
            method(self)
        except AssertionError:
            raise
        except Exception as exc:
            self.fail(f"{method.__name__}: unexpected {type(exc).__name__}: {exc}")
    return checked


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
        self.enterContext(patch.dict(os.environ, DUFFEL_TOKEN=TOKEN))
        self.source = duffel.DuffelSource()
        for name in ("get_last_push_price", "get_last_push_snapshot", "track_plan_status"):
            self.enterContext(patch.object(notifier, name, return_value=None))


class DuffelContracts(OfflineCase):
    def setUp(self):
        super().setUp()
        self.post = self.enterContext(patch.object(duffel.httpx, "post", create=True))
        self.response = self.post.return_value = Mock(status_code=200)
        for module in (analyzer, notifier, aggregator):
            self.enterContext(patch.object(module, "datetime", Clock))
        for module in (analyzer, notifier):
            self.enterContext(patch.object(module, "shanghai_today", return_value=Clock.now().date()))

    def check_safe(self, result):
        raw = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.assertNotIn(TOKEN.encode("utf-8"), raw)
        self.assertNotIn(TOKEN, self.output.getvalue())

    def fetch(self, body):
        self.response.json.side_effect = [body]
        result = self.source.fetch("PVG", "KIX", DAY)
        self.check_safe(result)
        return result

    def offers(self, items):
        return self.fetch({"data": {"offers": items}})

    @contract
    def test_g01_duffel_fetch_isolates_malformed_offers_and_preserves_valid_sorted_enrichment_candidates(self):
        bad = invalid_offers()
        good = offer()
        good["slices"][0]["segments"][0]["marketing_carrier"]["name"] += "\ud800"
        items = [good, *bad, offer("JL892", "1320")]
        result = self.offers(items)
        self.post.assert_called_once()
        self.response.raise_for_status.assert_called_once_with()
        self.assertEqual(result["source_status"], "success")
        self.assertEqual(result["raw_result_count"], len(items))
        self.assertEqual(result["invalid_offer_count"], len(bad))
        self.assertEqual([(f["flight_combo"].replace(" ", ""), f["price"]) for f in result["flights"]],
                         [("JL892", 1320.0), ("MU501", 1500.0)])
        for f in result["flights"]:
            self.assertIs(f["extra"]["baggage_detail"]["checked"]["is_free"], True)
            for key in ("refund_fee", "change_fee"):
                self.assertEqual(f["extra"]["refund_change"][key], "免费")
        self.assertIn("index=", self.output.getvalue())

    @contract
    def test_g02_duffel_optional_subfield_isolation_and_top_level_response_classification(self):
        for value in (True, -20, float("inf"), float("nan")):
            self.assertEqual(duffel._duration_minutes(value), 0)
        for services in (42, {}, [None, "x"]):
            result = self.offers([dict(offer(), available_services=services)])
            self.assertEqual(result["source_status"], "success")
            self.assertFalse(result["flights"][0]["extra"]["seat_detail"]["seat_selectable"])
        for amount, free, price in (
            ("TBD", False, None), (True, False, None), ("-10", False, None),
            ("NaN", False, None), ("Infinity", False, None), (None, True, None),
            ("", True, None), ("0.00", True, 0.0), (0, True, 0.0), ("35.50", False, 35.5),
        ):
            row = offer()
            row["slices"][0]["segments"][0]["passengers"] = [None]
            row["available_services"] = [None, {"type": "seat", "total_amount": amount}]
            seat = self.offers([row])["flights"][0]["extra"]["seat_detail"]
            self.assertEqual(seat["cabin_class"], "economy")
            self.assertIs(seat["seat_selectable"], True)
            self.assertIs(seat["seat_free"], free)
            self.assertEqual(seat["seat_price"], price)
        for currency in (True, None, {}, []):
            self.assertEqual(self.offers([dict(offer(), total_currency=currency)])["flights"][0]["currency"], "")
        empty = self.offers([])
        self.assertEqual((empty["source_status"], empty["flights"], empty["reason"]),
                         ("empty", [], "HTTP成功但空结果"))
        for body in ([], None, {}, {"errors": [{"message": "Bearer " + TOKEN}]}, {"data": 1},
                     {"data": {}}, {"data": {"offers": {}}}, ValueError("token=" + TOKEN)):
            result = self.fetch(body)
            self.assertEqual((result["source_status"], result["raw_result_count"],
                              result["invalid_offer_count"], result["flights"]), ("failed", 0, 0, []))
            self.assertTrue(result["error"] and result["reason"])
        bad = self.offers([None, offer(price=-1)])
        self.assertEqual((bad["source_status"], bad["raw_result_count"], bad["invalid_offer_count"]),
                         ("failed", 2, 2))

    @contract
    def test_g03_request_cache_plan_and_collection_ledger_classify_duffel_partial_empty_and_all_bad_truthfully(self):
        for status, items, valid, replay in (
            ("success", [offer(), None, offer(price="-10")], 1, "cache"),
            ("empty", [], 0, "round_empty"),
            ("failed", [None, offer(price="0")], 0, "round_failed"),
        ):
            root = self.root / status
            root.mkdir()
            db = root / "observations.sqlite3"
            request_cache.reset_for_tests(root / "cache")
            request_cache.start_request_cache_round(status)
            observations_store.set_current_round(status, db)
            observations_store.init_observations_db(db)
            collection_ledger.init_collection_ledger(db)
            self.post.reset_mock()
            self.response.json.side_effect = [{"data": {"offers": items}}]
            plan = CollectionPlan()
            req = plan.add_request(self.source, "PVG", "KIX", DAY)
            request_cache.activate_collection_plan(plan.request_keys)
            report = plan.execute()
            self.assertFalse(report.ledger_degraded)
            outcome, = report.outcomes
            self.assertEqual(outcome.result["source_status"], status)
            cached, kind = request_cache.cached_fetch(self.source, "PVG", "KIX", DAY, include_cache_status=True)
            self.assertEqual((cached["source_status"], kind), (status, replay))
            self.post.assert_called_once()
            path = request_cache._cache_path(req.key)
            self.assertEqual(path.exists(), bool(valid))
            if valid:
                self.assertEqual(read(path)["result"]["invalid_offer_count"], 2)
            with observations_store.managed_observation_connection(db) as conn:
                cells = conn.execute("SELECT execution_status, raw_result_count, valid_result_count "
                                     "FROM collection_cells WHERE source='duffel'").fetchall()
                self.assertEqual([tuple(row) for row in cells], [(status, len(items), valid)])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM observations WHERE source='duffel'").fetchone()[0], 0)

    def collect(self, enrichments, *, matrix=False):
        by_cabin = {"economy": SimpleNamespace(name="juhe"), "business": SimpleNamespace(name="serpapi")}
        cabins = list(enrichments)
        listing = [by_cabin[cabin] for cabin in cabins]
        agg = aggregator.FlightAggregator(listing, [self.source], route_type="international")

        def resolve(source, origin, dest, day, pax, cabin, **kwargs):
            if source.name in ("juhe", "serpapi"):
                return primary(origin, cabin, source.name), "cache", None, True
            return deepcopy(enrichments[cabin])

        with patch.object(aggregator, "cached_fetch", side_effect=resolve):
            if matrix:
                return main.collect_for_airport_matrix(
                    agg, ["PVG", "SHA"], ["KIX"], DAY, cabin_classes=cabins, route_type="international")
            direct = agg.collect("PVG", "KIX", DAY, cabin_classes=cabins)
        outcomes = []
        for cabin, result in enrichments.items():
            status = result.get("source_status", "failed") if isinstance(result, dict) else "failed"
            if status.startswith("skipped") or status == "not_configured":
                status = "skipped"
            elif status.startswith("failed"):
                status = "failed"
            listing_source = by_cabin[cabin]
            for source, data, state in (
                (listing_source, primary("PVG", cabin, listing_source.name), "success"),
                (self.source, result, status),
            ):
                key = request_cache.cache_key(source, "PVG", "KIX", DAY, None, cabin)
                outcomes.append(SimpleNamespace(request_key=key, execution_status=state, result=data))
        replay = agg.collect_from_outcomes("PVG", "KIX", DAY, outcomes, cabin_classes=cabins)
        self.assertEqual(direct, replay)
        self.assertEqual(agg.last_outcome_reads, 2 * len(cabins))
        self.check_safe(direct)
        return direct

    def payload(self, result):
        flights = [collector._normalize_detail_flight(deepcopy(f)) for f in result["flights"]]
        analysis = analyzer.analyze_all_flights(flights, user_preferences={
            "need_baggage": "optional", "route_type": "international",
        })
        analysis["source_errors"] = result["source_errors"]
        route = dict(origin="PVG", destination="KIX", route_type="international",
                     depart_date=DAY, round_trip=False)
        data = notifier.build_notification_payload(
            analysis, route_info=route, subscription=dict(route, id="r102", need_baggage="optional"),
            price_history=[], source_stats=result["source_stats"])
        self.assertTrue(data["recommended_plans"])
        return data

    @contract
    def test_g04_aggregator_enrichment_reports_failed_empty_skipped_and_not_configured_truthfully_in_both_entrypoints(self):
        cases = [
            (failure("HTTP 503"), FAILED), (failure(), FAILED),
            (failure("exhausted", "failed_quota"), FAILED), (None, FAILED),
            ({"source_status": "failed", "invalid_offer_count": 2, "reason": "HTTP成功但无有效报价"}, FAILED),
            ({"source_status": "empty", "flights": []}, "empty"),
            ({"source_status": "not_configured"}, "not_configured"),
        ]
        for suffix in ("conditional", "quota_protection", "source_disabled", "panel_only"):
            cases.append(({"source_status": "skipped_" + suffix}, "skipped"))
        for item, expected in cases:
            data = self.collect({"economy": item})
            stats = data["source_stats"]["duffel"]
            self.assertEqual(stats["status"], expected)
            self.assertEqual(stats["count"], 0)
            self.assertEqual(stats["cabin_statuses"], {"economy": "failed" if expected == FAILED else expected})
            self.assertEqual((data["source"], data["sources_used"]), ("juhe", "juhe"))
            self.assertEqual([(f["flight_combo"], f["price"]) for f in data["flights"]], [("MU501", 800)])
            self.assertIs(data["flights"][0]["has_baggage_info"], False)
            for key in ("fetch_evidence_units", "collection_freshness"):
                self.assertEqual([r["source"] for r in data[key]], ["juhe"])
            if expected == FAILED:
                error, = data["source_errors"]
                self.assertEqual((error["source"], error["cabin_class"]), ("duffel", "economy"))
                for key in ("error_type", "errno", "retry_count", "path"):
                    if item and key in item:
                        self.assertEqual(error[key], item[key])
            else:
                self.assertEqual(data["source_errors"], [])
        for prefix in ("Bearer ", "api_key=", "access_token=", "duffel_token=", "token=", "authorization=", "key="):
            self.assertNotIn(TOKEN, aggregator._redact_api_key(prefix + TOKEN))

    @contract
    def test_g05_multi_cabin_partial_enrichment_and_partial_bad_offer_end_to_end_preserve_r94_offer_binding(self):
        partial = self.offers([offer(), offer(price="NaN"), None])
        result = self.collect({"economy": partial, "business": failure()})
        stats = result["source_stats"]
        self.assertEqual(stats["enriched_count"], 1)
        self.assertEqual(stats["duffel"]["invalid_offer_count"], 2)
        self.assertEqual(stats["duffel"]["status"], "部分成功（仅用于行李退改信息）")
        self.assertEqual(stats["duffel"]["cabin_counts"], {"economy": 1, "business": 0})
        self.assertEqual(stats["duffel"]["cabin_statuses"], {"economy": "success", "business": "failed"})
        error, = result["source_errors"]
        self.assertEqual((error["source"], error["cabin_class"]), ("duffel", "business"))
        self.assertIn("***", error["error"])
        economy, business = result["flights"]
        self.assertEqual((economy["price"], economy["cabin_class"]), (800, "economy"))
        self.assertTrue(economy["has_baggage_info"])
        self.assertIs(economy["baggage_offer_matched"], False)
        self.assertIs(economy["refund_change_offer_matched"], False)
        self.assertEqual((business["price"], business["cabin_class"]), (1800, "business"))
        self.assertIs(business["has_baggage_info"], False)
        data = self.payload(result)
        self.assertEqual(data["recommended_plans"][0]["price"], 800)
        push = notifier.render_pushplus_sections(deepcopy(data))
        for text in (notifier.render_email(deepcopy(data))[1], notifier.prepare_push_render(push).content,
                     notifier.render_detail_html(deepcopy(data))):
            for claim in ("免费退改", "免费退票", "免费改签", "不含托运", "不含免费托运", "已含托运", TOKEN):
                self.assertNotIn(claim, text)

    @contract
    def test_g06_downstream_health_check_airport_matrix_and_notification_degradation_isolation_on_duffel_failure(self):
        history = {}
        for count in (1, 2, 3, 0):
            item = failure() if count else self.offers([offer()])
            result = self.collect({"economy": item}, matrix=True)
            stats = result["source_stats"]
            coverage = stats["_airport_coverage"]["outbound"]
            self.assertIs(coverage["complete"], True)
            self.assertEqual(coverage["covered_pair_count"], 2)
            self.assertEqual(result["collection_outcome"], "quoted")
            info = {"duffel": stats["duffel"]}
            history, warnings = health_check._apply_source_history_updates(history, info, now=STAMP)
            self.assertEqual(history["duffel"]["consecutive_failures"], count)
            self.assertEqual(warnings, ["数据源异常：duffel连续3次失败"] if count == 3 else [])
            self.assertEqual("\u2705" in notifier.format_source_summary(info), not count)
            self.assertNotIn(self.payload(result)["push_type"], ("数据源受限", "数据不完整"))
        for status in ("empty", "skipped_panel_only"):
            result = self.collect({"economy": {"source_status": status}}, matrix=True)
            self.assertNotIn("\u2705", notifier.format_source_summary({"duffel": result["source_stats"]["duffel"]}))


class IndependentGuards(OfflineCase):
    def run_checks(self, *checks):
        result = unittest.TestSuite(checks).run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (len(checks), [], [], []))

    def test_g07_scoped_protected_modules_eof_ast_no_live_api_sqlite_and_duffel_gateway_contracts_hold(self):
        from test_email_no_live_api_sink import EmailNoLiveApiSinkContractTest
        from test_pushplus_no_live_api_sink import PushPlusNoLiveStaticContractTest
        from test_sqlite_connection_lifecycle import SqliteConnectionLifecycleContractTest

        self.assertEqual(len(PROTECTED), 40)
        self.assertEqual(len(ENDINGS), 15)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        self.assertEqual(sum(map(len, LOCKS.values())), 24)
        for name, locks in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            if name == "sources/duffel_source.py":
                posts = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                         and ast.unparse(n.func) == "httpx.post"]
                self.assertEqual([ast.unparse(n) for n in posts],
                                 ["httpx.post(DUFFEL_URL, json=payload, headers=headers, timeout=30)"])
                self.assertIn('"passengers": [{"type": "adult"}]', source)
                self.assertIn('"Duffel-Version": "v2"', source)
                self.assertIn("response.raise_for_status()", source)
            for fn, expected in locks.items():
                node = tree
                for part in fn.split("."):
                    node, = [n for n in node.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
                             and n.name == part]
                segment = ast.get_source_segment(source, node)
                self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), expected, fn)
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
