"""R91: same-day plans, transparent exclusions and regular price history."""

import ast
from contextlib import closing, redirect_stdout
from copy import deepcopy
from datetime import datetime
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

import analyzer
import api_usage
import config_loader
import main
import notifier
import pushplus_sections
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
DAY = "2030-05-01"
MEETING = dict(business_start="11:00", business_end="16:00", destination_transport_min=20,
               airport_advance_min=40, arrival_exit_min=10, delay_buffer_min=10,
               pre_meeting_buffer_min=5, post_meeting_buffer_min=5)
LEGACY = ("same_day_base_flights", "raw_valid_flights", "raw_valid_outbound",
          "all_flights", "qualified_flights", "economy_recommendations")
POOL = "roundtrip_candidate_flights"
PROTECTED = {
    "main.py": (196457, "ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26"),
    "delivery_receipts.py": (28106, "e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d"),
    "detail_access.py": (2111, "bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01"),
    "notifier.py": (678109, "11039470d364dada701884ddb9cb76f376b8803a7edf7c238d509c23b89a4190"),
    "pushplus_sections.py": (7095, "abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2"),
    "subscription_repository.py": (12753, "0744f3ac551fc5505b0592e60c9fafb11b5faa79a53495b94983008c86e8abd6"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
    "notification_config.py": (1941, "df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452"),
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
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
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
    "test_same_day_business_mode.py": (77107, "066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
}
ENDINGS = {"analyzer.py": 7, "notifier.py": 18, "main.py": 1, "delivery_receipts.py": 1,
           "detail_access.py": 1, "runtime_backup.py": 1}
# R55, R60, R62 and R80 share one make_domestic_tags lock.
SCOPES = {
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
        "_deliver_notification": "f2d8c073a3271dadde15f04ec1687a6a8d8f0e6070e4eefc5811d9cfef1e55c3",
        "_process_scheduled_subscription": "62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7",
        "load_file_subscriptions": "0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390"
    },
    "web_form.py": {
        "build_subscription": "d9138bc2be4914a303a116b0fe0321eca8443b2a46147ba2335a5622c2305432"
    },
    "atomic_json_store.py": {
        "update_json": "78f415d4292bf9b893aaaab9b76573ea32d9c45a5405cd200d452b7ba07e6b02"
    },
    "analyzer.py": {
        "verify_fare_rules": "c0120524c3e675e88c602b3e18c62d3f8989c20faed0e4048d9c5a26b75a885d",
        "parse_flight_time": "dfbff457554895bf182c1c80900ac82f64c94d7aeaff28189ce547c85c31069f",
        "overall_score": "c762984d55d286c49e4f69387290c131161c5e8ebdcfaee796fdcf1f38296745",
        "calc_transfer_risk": "660cb5ea9a31f053122f705765a3299969f0bd14555c7d65509e5d3ad982e829",
        "comfort_score": "cb8973e4bd46b111364a272ec394ea3cb8f84c87fa8dc0bb3413340b96ed16f8",
        "_max_layover_minutes": "4e4c727aa34e7c9bf8223796a76c95b0d72fe6b27e9859f44d952ab07d8e2918",
        "_min_layover_minutes": "334a2adbf312e3a90fff48d7ac830900efedd271e83db62a5b07820240dd04fe",
        "evaluate_connection_safety": "a8dfd3dd3f3d4a109076352b8f9695721e0b771bb7eec6021bffdf1591715504",
        "_inspect_connection_waits": "56edd6d9dc7ba74d7e4f404938bebfb96d5e1c96ce8be7be4fc95a7ca6f2f03e",
        "_flight_comfort_score": "6afcdd19c1a7280854b52b34a706f0d96ab3d1ba04238bd29be14469f2c29a4b",
        "match_time_preference": "ce0bbaf1024f6d98e16271b3580a5d7b55c8b0ebda1fcbdb636e9163f5f4d5ce",
        "calculate_price_references": "2bed9302d3906bde5056ac12f301b32313adbe4776ec0665757a7f5e970fcc83",
        "analyze_roundtrip_prices": "dc560ba48f9920a2d49eaae3c3e93b652afa58db50943555e667f36a31484c1f",
        "_minutes_datetime": "5db57eb07bab030345e56b18e39187bb3bb3798fd160893890329f5d4353388a",
        "_assert_dated_datetime": "2894d2ad899d49e7734fd9e94c0507b2996c8f7f8a7d323c8d85fe35b0d1600e",
        "_same_day_outbound_passes_window": "021bf32d509b8d4290189bfeb344e5679dd4b773b87d3d035e16d58e79c94d16",
        "_same_day_return_passes_window": "cd498b9394640c67b82989c5ec3caa6b369ba083481dcc570ea4c951b8250eda",
        "_minutes_to_text": "4fbb12f15cc6d847e37f7200ae2279cbd50e2314b67bc67d93f160bcfa3fe87d",
        "_parse_window_text_minutes": "c7fd8a37feff2dd3aeaa8df8d23b64953bc9b404dedd4b92347c02d662908aac",
        "_window_datetime_from_minutes_or_text": "8277a3554e5a960008e261ebcf944bd3a9ac6d77ff4bc9491a43ecd32359b791",
        "_relative_time_text": "b37eec6d355968bb11594880218c1799d264fe6c5152d3a2e230886a579b4f16",
        "detect_price_anomalies": "d42ce8b6c0e0a1a5e993b02131c7b8a6c9c5475a958d1012c4acd9d1dd65d102",
        "price_tolerance_advice": "7165919aca631da7d0a752ff25ac745c363a28f4c4c8ac9140d8d6ae7b2725d4",
        "calc_execution_grade": "ffb34683a2bdad4bc98ca2e3e907b2f345453eae62d1d37e1a1f75edd827f80e",
        "generate_decision_summary": "528f28c0f00d7907097315e07bf008233935e5d355b3de712bfda4b47464c78e",
        "evaluate_purchase_budget": "9a4529c88eff6af0d40a262b4420734f6aed1e771923bad60b103534e1474d9b",
        "_depart_timestamp": "188ea6b83bc4bb5efb8f35734b8c0d8a19026a9f871912f086952346dba33e63",
        "_comparable_window_prices": "1401da9f09ea80b0ea640e7ca4a8f632271ab7ae3a26234fad04886cf501d901",
        "conditional_percentile": "d576bffac8979423f33e48d430f078949831ecb702f36142ff9332408919ef40",
        "_reason": "ad51173d29a9a9abdab4e6c989300620fcf5f7021d0ced3e1eec32f8170eaef0",
        "generate_signal_v2": "6d4b3aaf2a48af0be2053ca304ad2e891768d6ac6d98433f4ac1f0f7e29a7a76",
        "make_domestic_tags": "ae54c64245e8a2678617e3c6094d7176792ab74a4ed40e18aad988f0732426a0",
        "evaluate_checked_baggage_eligibility": "25ab82bbc6a82e51276c9670dbaf1550d048890acb15810f8c71a9a2940f423c",
        "has_verified_free_checked_baggage": "dc0db1b89d44dbfb2118f68421315367338f63148c059b8639e3eacd96a60319",
        "evaluate_refund_change_eligibility": "dbd08e494a6063a56d36ed542e224fde40e661e5192f3411a9eeef3c53f08dd7",
        "travel_profile_explanation": "0e41b288f8a8c0e586495809d612500186cc00960b27ed7d0a8e0e15f92afe27"
    }
}
INSPECT = {
    "parse_flight_time": "9a55d7e7d427adf2469b269546262ebc3d3264ec7f7cae4b7df537f1a4177297",
    "match_time_preference": "2e21c6f1cb34a5300b194c59b167b52753e321f2d7e696685c153f64c98af93f"
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def flight(number=None, *, back=False, price=800, times=None, day=DAY, end_day=None, **fields):
    number = number or ("MU5702" if back else "MU5701")
    airline = {"CA": "中国国航 / Air China", "MM": "Peach Aviation"}.get(
        number[:2], "东方航空 / China Eastern")
    start, end = times or (("20:00", "22:00") if back else ("06:40", "08:40"))
    origin, dest = ("PEK", "SHA") if back else ("SHA", "PEK")
    end_day = end_day or day
    row = dict(flight_combo=number, flight_no=number, airline=airline, airlines=[airline],
               price=price, currency="CNY", source="juhe", data_source="juhe",
               cabin_class="economy", route_type="domestic", route_summary=f"{origin}-{dest}",
               departure_airport=origin, arrival_airport=dest, departure_date=day, arrival_date=end_day,
               departure_time=start, arrival_time=end, total_duration_min=120, stops=0, layovers=[],
               segments=[dict(flight_no=number, airline=airline, carrier_code=number[:2],
                              dep_airport=origin, arr_airport=dest, dep_time=f"{day} {start}",
                              arr_time=f"{end_day} {end}", duration_min=120)])
    row.update(fields)
    return row


def included(**fields):
    return flight(fare_rules={"baggage": {"included": True, "checked_kg": 20, "checked_pieces": 1},
                              "applicable_to_current_quote": True},
                  applicable_to_current_quote=True, **fields)


def transfer():
    row = flight("MU781", times=("09:00", "14:30"), stops=1, total_duration_min=330,
                 layovers=[dict(airport="WUH", next_airport="WUH", wait_minutes=150)])
    segment = row["segments"][0]
    row["segments"] = [dict(segment, arr_airport="WUH", arr_time=DAY + " 10:30", duration_min=90),
                       dict(segment, flight_no="MU802", dep_airport="WUH",
                            dep_time=DAY + " 13:00", duration_min=90)]
    return row


def analyze(rows, *, back=False, **preferences):
    prefs = dict(round_trip=True, same_day_round_trip=True, depart_date=DAY, return_date=DAY,
                 direction="return" if back else "outbound", route_type="domestic")
    prefs.update(preferences)
    result = analyzer.analyze_all_flights(rows, user_preferences=prefs)
    result["depart_date"] = DAY
    return result


def pair(out, inbound):
    return analyzer.analyze_round_trip(out, inbound, emit_diagnostics=False)


def numbers(rows):
    return [row["flight_combo"] for row in rows]


class SameDayContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", self.root / "absent.yaml"))
        self.enterContext(patch.object(api_usage, "DEFAULT_USAGE_PATH", self.root / "usage.json"))
        self.enterContext(patch.object(storage, "DB_PATH", self.root / "prices.db"))
        self.enterContext(patch.object(analyzer, "safe_log"))
        self.enterContext(patch.object(notifier, "safe_log"))

    def assert_history(self, out, inbound, result, scenario):
        prices = tuple(result[key] for key in ("outbound_min", "return_min", "total_min"))
        self.assertEqual(prices, (800, 800, 1600))
        for suffix, leg in (("out", out), ("back", inbound)):
            rows = main._constraint_history_flights(leg)
            storage.save_flight_details(scenario + suffix, DAY, rows, constraint_fingerprint=scenario)
        storage.save_roundtrip_snapshot(scenario, DAY, DAY, *prices, collected_at=None,
                                        constraint_fingerprint=scenario)
        with closing(sqlite3.connect(storage.DB_PATH)) as db:
            history = db.execute("SELECT outbound_lowest, return_lowest, roundtrip_lowest "
                                 "FROM roundtrip_price_history WHERE route=?", (scenario,)).fetchall()
            details = db.execute("SELECT flight_combo, price FROM flight_details "
                                 "WHERE route IN (?, ?) ORDER BY flight_combo",
                                 (scenario + "out", scenario + "back")).fetchall()
        self.assertEqual(history, [(800.0, 800.0, 1600.0)])
        self.assertEqual(details, [("MU5701", 800.0), ("MU5702", 800.0)])

    def test_g01_excluded_airlines_and_lcc_never_reenter_same_day_plan_a_or_regular_history(self):
        for mode, prefs in (("meeting_window", MEETING), ("default_day_trip", {})):
            for code, policy in (("CA", dict(exclude_airlines=["国航"])),
                                 ("MM", dict(airline_policy="no_lcc")),
                                 ("MM", dict(lcc_policy="exclude_lcc"))):
                out = analyze([flight(code + "1501", price=250), flight()], **prefs, **policy)
                inbound = analyze([flight(code + "1502", back=True, price=250), flight(back=True)],
                                  back=True, **prefs, **policy)
                result = pair(out, inbound)
                for leg, number in ((out, "MU5701"), (inbound, "MU5702")):
                    self.assertEqual(numbers(leg[POOL]), [number])
                    self.assertEqual(numbers(leg["same_day_base_flights"]), [number])
                    self.assertIsNot(leg[POOL], leg["same_day_base_flights"])
                self.assertEqual(result["filter_counts"]["same_day_mode"], mode)
                for key in ("top_combinations", "same_day_combos"):
                    self.assertEqual(len(result[key]), 1)
                    combo = result[key][0]
                    self.assertEqual(numbers([combo["outbound"], combo["return"]]), ["MU5701", "MU5702"])
                    self.assertEqual((combo["outbound_price"], combo["return_price"], combo["total_price"]),
                                     (800, 800, 1600))
                self.assert_history(out, inbound, result, mode + next(iter(policy)))
                if code == "CA":
                    excluded = result["excluded_roundtrip_combos"]
                    self.assertTrue(any(c["total_price"] == 1050 and "命中用户排除航司" in c["reason"]
                                        for c in excluded), excluded)

    def test_g02_explicit_empty_candidate_pool_never_falls_back_and_non_list_raises_type_error(self):
        rows = {key: [flight()] for key in (*LEGACY, "reference_flights")}
        rows.update(user_preferences=dict(same_day_round_trip=True, depart_date=DAY), depart_date=DAY)
        rows[POOL] = []
        self.assertEqual(analyzer._all_roundtrip_flights_for_same_day(rows), [])
        result = pair(rows, analyze([flight(back=True)], back=True))
        self.assertEqual(result["same_day_combos"], [])
        self.assertEqual(result["top_combinations"], [])
        for invalid in (None, {}, "MU5701", 123):
            with self.assertRaisesRegex(TypeError, "roundtrip_candidate_flights 必须是列表；缺键时才回退旧候选池"):
                analyzer._all_roundtrip_flights_for_same_day({**rows, POOL: invalid})
        for flights, kwargs, error in (
            ([], {}, "no_flights"),
            ([flight(price=0), flight(price=-1)], {}, "no_valid_prices"),
            ([flight()], dict(departure_reference_now=datetime.fromisoformat(DAY + "T12:00:00+08:00")),
             "no_flights"),
            ([flight(total_duration_min=None)], {}, "no_actionable_flights"),
            ([flight(cabin_class="business")], dict(user_preferences={"cabin_allocation": {}}),
             "no_economy_candidates"),
            ([flight("CA1501")], dict(user_preferences={"exclude_airlines": ["国航"]}), "no_flights"),
        ):
            response = analyzer.analyze_all_flights(flights, **kwargs)
            self.assertEqual(response.get("error"), error)
            for key in (POOL, "same_day_base_flights"):
                self.assertEqual(response.get(key), [], (key, error))

    def test_g03_same_day_combo_legs_preserve_all_five_enrichment_groups_and_risk_grades(self):
        out = analyze([flight(data_source="小代理")], **MEETING)
        inbound = analyze([flight(back=True, data_source="小代理")], back=True, **MEETING)
        result = pair(out, inbound)
        for key in ("top_combinations", "same_day_combos"):
            self.assertTrue(result[key])
            combo = result[key][0]
            total = 0
            for side, leg in (("outbound", out), ("return", inbound)):
                f = combo[side]
                for field in ("transfer_risk", "fare_verification", "price_estimate"):
                    self.assertIsInstance(f.get(field), dict, field)
                    self.assertTrue(f[field])
                self.assertIn("level", f["transfer_risk"])
                amount = f["price_estimate"]["transaction_price"]
                self.assertGreater(amount, f["price"])
                total += amount
                for field in ("availability", "buyability", "execution_risk"):
                    self.assertTrue(f.get(field), field)
                self.assertIn(f["execution_grade"], ("A", "B", "C", "D"))
                for field in ("punctuality", "logistics_notes", "effective_cost", "domestic_tags",
                              "scores", "value_score", "final_score"):
                    self.assertIn(field, f)
                    self.assertEqual(f[field], leg[POOL][0][field])
                self.assertEqual(f, leg["same_day_base_flights"][0])
            self.assertEqual(combo["transaction_total"], total)
            self.assertGreater(total, combo["total_price"])
        route = dict(origin="SHA", destination="PEK", depart_date=DAY, return_date=DAY,
                     round_trip=True, same_day_round_trip=True, route_type="domestic")
        payload = notifier.build_notification_payload({**out, "return_analysis": inbound, "round_trip_analysis": result, "round_trip": True}, out, inbound, route_info=route, price_history=[])
        self.assertTrue(payload["recommended_plans"])
        plan = payload["recommended_plans"][0]
        best = result["top_combinations"][0]
        self.assertEqual(plan["estimated_price"], best["transaction_total"])
        self.assertEqual(plan["risk"], max(best[side]["execution_grade"] for side in ("outbound", "return")))
        self.assertNotEqual(plan["risk"], "未知")

    def test_g04_hard_constraint_isolation_and_genuine_time_conflict_alternatives_coexist(self):
        for rule, row in ((dict(direct_only="must"), transfer()),
                          (dict(need_baggage="required"), flight()),
                          (dict(refund_flexibility="required"), flight())):
            out = analyze([row], **rule)
            self.assertEqual(out[POOL], [])
            self.assertTrue(out.get("reference_flights") or out.get("excluded_flights"))
            if "direct_only" in rule:
                self.assertEqual(numbers(out["reference_flights"]), ["MU781"])
                self.assertIs(out["reference_flights"][0]["reference_only"], True)
            inbound = analyze([flight(back=True)], back=True, **rule)
            for leg in (inbound, {**inbound, POOL: [], "all_flights": [], "same_day_base_flights": []}):
                result = pair(out, leg)
                self.assertTrue(result["same_day_round_trip"])
                self.assertEqual(result["same_day_combos"], [])
                self.assertEqual(result["top_combinations"], [])
                self.assertFalse(any(a["category"] == "same_day_earliest" for a in result["same_day_alternatives"]))

        prefs = dict(MEETING, business_start="09:00", business_end="17:00", exclude_airlines=["国航"])
        out = analyze([flight("CA1501", price=250, times=("05:30", "07:30")),
                       flight("MU5799", times=("12:30", "14:30"))], **prefs)
        inbound = analyze([flight(back=True)], back=True, **prefs)
        out["previous_day_flights"] = [
            flight("MU5801", day="2030-04-30", times=("18:00", "20:00")),
            flight("MU5803", day="2030-04-30", end_day=DAY, times=("23:00", "01:00")),
        ]
        inbound["next_day_flights"] = [flight("MU5804", back=True, day="2030-05-02", times=("08:00", "10:00"))]
        result = pair(out, inbound)
        self.assertIs(result["same_day_time_conflict"], True)
        self.assertTrue(result["same_day_no_feasible_note"])
        self.assertEqual(numbers(result["closest_same_day_outbound_options"]), ["MU5799"])
        self.assertEqual(result["top_combinations"], [])
        alternatives = result["same_day_alternatives"]
        self.assertTrue({"previous_evening", "previous_redeye", "same_day_earliest"}
                        <= {a["category"] for a in alternatives})
        earliest = [a["outbound"] for a in alternatives if a["category"] == "same_day_earliest"]
        self.assertEqual(numbers(earliest), ["MU5799"])
        self.assertNotIn("CA1501", json.dumps(alternatives))

    def test_g05_dedupe_identity_distinguishes_airports_cabin_and_fare_rules_while_collapsing_true_duplicates(self):
        first = flight()
        choices = [first, flight(departure_airport="PVG", arrival_airport="PKX"),
                   flight(departure_airport="PVG"), flight(arrival_airport="PKX"),
                   flight(cabin_class="business"), included(), flight(refundable=True),
                   flight(checked_baggage_fee_spec={"price": 60, "unit": "piece"}),
                   flight(baggage_services=[{"piece": 1}]), flight(extra={"checked_baggage_allowed": True}),
                   flight(offer_id="offer2"), flight(fare_brand="flex"), flight(fare_basis="Y")]
        rows = choices + deepcopy(choices)
        self.assertEqual(analyzer._all_roundtrip_flights_for_same_day({POOL: rows}), choices)
        for side in ("outbound", "return"):
            combos = [{"outbound": first, "return": flight(back=True), side: f} for f in rows]
            self.assertEqual(analyzer._dedupe_roundtrip_combinations(combos), combos[:len(choices)])
        cheaper = dict(outbound=first, **{"return": flight(back=True)})
        dearer = dict(cheaper, outbound=flight(price=860))
        self.assertEqual(analyzer._dedupe_roundtrip_combinations([cheaper, dearer]), [cheaper])
        for price in (800, 860):
            paid = flight(checked_baggage_allowed=False, fare_rules={"baggage": {"included": False}})
            free = included(price=price)
            self.assertEqual(analyzer._all_roundtrip_flights_for_same_day({POOL: [paid, free]}), [paid, free])
            out = analyze([paid, free], need_baggage="required")
            inbound = analyze([included(back=True)], back=True, need_baggage="required")
            result = pair(out, inbound)
            self.assertTrue(result["same_day_combos"])
            leg = result["same_day_combos"][0]["outbound"]
            self.assertEqual(leg["price"], price)
            self.assertTrue(analyzer.has_verified_free_checked_baggage(leg))

    def test_g06_legacy_keyless_compatibility_filters_reference_only_invalid_prices_and_lcc(self):
        invalid = [flight("MU9701", reference_only=True), flight("MM80"), {}, None, 42]
        invalid.extend(flight(price=p) for p in (True, False, None, -10, 0, float("nan"), float("inf")))
        valid = [flight(f"MU80{i}") for i in range(len(LEGACY))]
        legacy = {name: [*invalid, f, deepcopy(f)] for name, f in zip(LEGACY, valid)}
        legacy["user_preferences"] = {"lcc_policy": "exclude_lcc"}
        self.assertEqual(analyzer._all_roundtrip_flights_for_same_day(legacy), valid)
        self.assertEqual(analyzer._all_roundtrip_flights_for_same_day({**legacy, POOL: invalid + valid}), valid)

    def test_g07_protected_modules_ast_locks_eof_newlines_and_l3_handoff_integrity(self):
        self.assertEqual(len(PROTECTED), 30)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), digest(raw)), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        self.assertEqual({name: len(items) for name, items in SCOPES.items()},
                         {"analyzer.py": 36, "notifier.py": 12, "main.py": 6,
                          "atomic_json_store.py": 1, "web_form.py": 1})
        for name, items in SCOPES.items():
            text = (ROOT / name).read_text(encoding="utf-8-sig")
            nodes = ast.parse(text).body
            for fn, expected in items.items():
                node, = [n for n in nodes if isinstance(n, ast.FunctionDef) and n.name == fn]
                self.assertEqual(digest(ast.get_source_segment(text, node).encode("utf-8")), expected, fn)
        self.assertEqual(len(INSPECT), 2)
        for fn, expected in INSPECT.items():
            self.assertEqual(digest(inspect.getsource(getattr(analyzer, fn)).encode("utf-8")), expected, fn)

    def test_g08_frozen_three_surfaces_form_normalization_and_normal_roundtrip_baseline_hold(self):
        from tests.test_return_phase_processing import BASELINE_NORMAL_SHA, ReturnPhaseProcessingTest

        fixture = json.loads((FIXTURES / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        for content, size, sha in (
            (notifier.render_email(deepcopy(fixture))[1],
             53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (pushplus_sections.prepare_push_render(notifier.render_pushplus_sections(deepcopy(fixture))).content,
             5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (notifier.render_detail_html(deepcopy(fixture)),
             54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        ):
            raw = content.encode("utf-8")
            self.assertEqual((len(raw), digest(raw)), (size, sha))
        baseline = json.loads((FIXTURES / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(baseline["scenarios"]), 11)
        for name, case in baseline["scenarios"].items():
            for page in ("quick", "full"):
                form = MultiDict((k, str(v)) for k, values in case["form_input"].items()
                                 for v in (values if isinstance(values, list) else [values]))
                form["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        self.assertEqual(BASELINE_NORMAL_SHA, "c7026374d8360b07faa053b401d8c91d28d0403bdc940f71827255863bab6210")
        result = unittest.TestResult()
        unittest.TestSuite([ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
