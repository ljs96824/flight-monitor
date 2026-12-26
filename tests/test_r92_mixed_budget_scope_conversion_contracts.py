"""R92: mixed target and cap scopes must behave like same-axis inputs."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

import analyzer
import api_usage
import config_loader
import main
import notifier
import plan_tracker
import pricing
import pushplus_sections
import storage
import web_form

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
PP = "per_person"
ALL = "all"
PROTECTED = {'analyzer.py': (583835, 'c2fcf686f2eebc736cbd4e69338d413367f0b1d6c0c1756a96d26e1cfd498988'),
 'api_usage.py': (28180, '2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b'),
 'cabin_allocation.py': (7001, '4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc'),
 'companion_constraints.py': (3037, 'a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b'),
 'config_loader.py': (8088, '198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0'),
 'constraint_fingerprint.py': (11459, 'b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9'),
 'constraint_summary.py': (3595, 'ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b'),
 'delivery_receipts.py': (28106, 'e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d'),
 'detail_access.py': (2111, 'bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01'),
 'domestic_fare_rules.py': (8262, '73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44'),
 'email_notifier.py': (12567, '9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89'),
 'form_concepts.py': (37206, 'cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6'),
 'form_pages.py': (77998, 'f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02'),
 'form_structure.py': (54341, 'dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe'),
 'main.py': (196457, 'ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26'),
 'mixed_cabin.py': (12079, 'cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2'),
 'notification_config.py': (1941, 'df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452'),
 'plan_tracker.py': (47076, 'b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11'),
 'price_estimator.py': (24491, '9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f'),
 'pricing.py': (5055, 'fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390'),
 'pushplus_sections.py': (7095, 'abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2'),
 'runtime_backup.py': (47264, '9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb'),
 'runtime_restore.py': (37529, 'd966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1'),
 'storage.py': (47792, '551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3'),
 'subscription_preflight.py': (5492, 'e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6'),
 'subscription_repository.py': (12753, '0744f3ac551fc5505b0592e60c9fafb11b5faa79a53495b94983008c86e8abd6'),
 'test_same_day_business_mode.py': (77107, '066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd'),
 'tests/fixtures/form_normalization_baseline_v1.json': (180179,
                                                        '88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9'),
 'tests/fixtures/frozen_email/economy_payload.json': (168149,
                                                      '85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b'),
 'web_form.py': (132908, 'e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9')}
ENDINGS = {'analyzer.py': 7,
 'delivery_receipts.py': 1,
 'detail_access.py': 1,
 'main.py': 1,
 'notifier.py': 18,
 'runtime_backup.py': 1}
SCOPES = {'analyzer.py': {'_assert_dated_datetime': '2894d2ad899d49e7734fd9e94c0507b2996c8f7f8a7d323c8d85fe35b0d1600e',
                 '_comparable_window_prices': '1401da9f09ea80b0ea640e7ca4a8f632271ab7ae3a26234fad04886cf501d901',
                 '_depart_timestamp': '188ea6b83bc4bb5efb8f35734b8c0d8a19026a9f871912f086952346dba33e63',
                 '_flight_comfort_score': '6afcdd19c1a7280854b52b34a706f0d96ab3d1ba04238bd29be14469f2c29a4b',
                 '_inspect_connection_waits': '56edd6d9dc7ba74d7e4f404938bebfb96d5e1c96ce8be7be4fc95a7ca6f2f03e',
                 '_max_layover_minutes': '4e4c727aa34e7c9bf8223796a76c95b0d72fe6b27e9859f44d952ab07d8e2918',
                 '_min_layover_minutes': '334a2adbf312e3a90fff48d7ac830900efedd271e83db62a5b07820240dd04fe',
                 '_minutes_datetime': '5db57eb07bab030345e56b18e39187bb3bb3798fd160893890329f5d4353388a',
                 '_minutes_to_text': '4fbb12f15cc6d847e37f7200ae2279cbd50e2314b67bc67d93f160bcfa3fe87d',
                 '_parse_window_text_minutes': 'c7fd8a37feff2dd3aeaa8df8d23b64953bc9b404dedd4b92347c02d662908aac',
                 '_reason': 'ad51173d29a9a9abdab4e6c989300620fcf5f7021d0ced3e1eec32f8170eaef0',
                 '_relative_time_text': 'b37eec6d355968bb11594880218c1799d264fe6c5152d3a2e230886a579b4f16',
                 '_same_day_outbound_passes_window': '021bf32d509b8d4290189bfeb344e5679dd4b773b87d3d035e16d58e79c94d16',
                 '_same_day_return_passes_window': 'cd498b9394640c67b82989c5ec3caa6b369ba083481dcc570ea4c951b8250eda',
                 '_window_datetime_from_minutes_or_text': '8277a3554e5a960008e261ebcf944bd3a9ac6d77ff4bc9491a43ecd32359b791',
                 'analyze_roundtrip_prices': 'dc560ba48f9920a2d49eaae3c3e93b652afa58db50943555e667f36a31484c1f',
                 'calc_execution_grade': 'ffb34683a2bdad4bc98ca2e3e907b2f345453eae62d1d37e1a1f75edd827f80e',
                 'calc_transfer_risk': '660cb5ea9a31f053122f705765a3299969f0bd14555c7d65509e5d3ad982e829',
                 'calculate_price_references': '2bed9302d3906bde5056ac12f301b32313adbe4776ec0665757a7f5e970fcc83',
                 'comfort_score': 'cb8973e4bd46b111364a272ec394ea3cb8f84c87fa8dc0bb3413340b96ed16f8',
                 'conditional_percentile': 'd576bffac8979423f33e48d430f078949831ecb702f36142ff9332408919ef40',
                 'detect_price_anomalies': 'd42ce8b6c0e0a1a5e993b02131c7b8a6c9c5475a958d1012c4acd9d1dd65d102',
                 'evaluate_checked_baggage_eligibility': '25ab82bbc6a82e51276c9670dbaf1550d048890acb15810f8c71a9a2940f423c',
                 'evaluate_connection_safety': 'a8dfd3dd3f3d4a109076352b8f9695721e0b771bb7eec6021bffdf1591715504',
                 'evaluate_purchase_budget': '9a4529c88eff6af0d40a262b4420734f6aed1e771923bad60b103534e1474d9b',
                 'evaluate_refund_change_eligibility': 'dbd08e494a6063a56d36ed542e224fde40e661e5192f3411a9eeef3c53f08dd7',
                 'generate_decision_summary': '528f28c0f00d7907097315e07bf008233935e5d355b3de712bfda4b47464c78e',
                 'generate_signal_v2': '6d4b3aaf2a48af0be2053ca304ad2e891768d6ac6d98433f4ac1f0f7e29a7a76',
                 'has_verified_free_checked_baggage': 'dc0db1b89d44dbfb2118f68421315367338f63148c059b8639e3eacd96a60319',
                 'make_domestic_tags': 'ae54c64245e8a2678617e3c6094d7176792ab74a4ed40e18aad988f0732426a0',
                 'match_time_preference': 'ce0bbaf1024f6d98e16271b3580a5d7b55c8b0ebda1fcbdb636e9163f5f4d5ce',
                 'overall_score': 'c762984d55d286c49e4f69387290c131161c5e8ebdcfaee796fdcf1f38296745',
                 'parse_flight_time': 'dfbff457554895bf182c1c80900ac82f64c94d7aeaff28189ce547c85c31069f',
                 'price_tolerance_advice': '7165919aca631da7d0a752ff25ac745c363a28f4c4c8ac9140d8d6ae7b2725d4',
                 'travel_profile_explanation': '0e41b288f8a8c0e586495809d612500186cc00960b27ed7d0a8e0e15f92afe27',
                 'verify_fare_rules': 'c0120524c3e675e88c602b3e18c62d3f8989c20faed0e4048d9c5a26b75a885d'},
 'atomic_json_store.py': {'update_json': '78f415d4292bf9b893aaaab9b76573ea32d9c45a5405cd200d452b7ba07e6b02'},
 'main.py': {'_deliver_notification': 'f2d8c073a3271dadde15f04ec1687a6a8d8f0e6070e4eefc5811d9cfef1e55c3',
             '_notification_forecast': 'c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f',
             '_notification_provenance_context': '0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba',
             '_notification_tcurve': 'fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a',
             '_process_scheduled_subscription': '62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7',
             'load_file_subscriptions': '0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390'},
 'notifier.py': {'_action_zone_label': '77c25445153ddf08491f8faaa891be65d79290eaeaa78a010ad056bb35ae53a8',
                 '_collected_datetime': '8235991c9e49725d09316ead36531767b153e03bb0bb5bf0d443a1cfb1de4f32',
                 '_collected_time_text': 'f1878902bc91e7db22f147ec1eed56f5d1a1da20df0a49103d590b7ebd20c5e4',
                 '_flight_is_daytime_enough': 'eabd426ba8b0f0641d069d76d13cb28711cd8a118d64edf369914a95a8db54e6',
                 '_flight_price_text': '50fe13b9098b059e1fb9be1339db5960cd7167cfc74a827142a48bfe7676f6d8',
                 '_format_comparison_details': 'e0c5df786f5fcdf76914ce8b54864edf40d30981fdd881f0876461c483341e34',
                 '_message_collected_time': '893f2892334b4dce92dec5b1ad7470be5b5ba2d90c2136b271c25d221f90b0f9',
                 '_payload_action_range': '2f7bd55acac47b4d307d40fe8321bd666ae3d5d31a63bb6a54a0e61e3c5d4dc4',
                 '_round_trip_combo_tags': '65520009a2ed49aea80a7d53d40861f1611a98546ae0581e7fb60805bdfccf63',
                 'build_notification_payload': '5db09e4d9d42c04def2766c544eb02f5fed5e24b2cfe0486a34b0c5d3ff14714',
                 'render_detail_html': 'cefe927d905e3f0cbe32c7f032dc2f81aa988e84a241eac70587175d86a539f6',
                 'render_email': '1dda41baa9b20b21fd14b3e703cafcd3b4e1cdbeb0150d617d7024f8ab217955',
                 'render_pushplus_sections': '75f4f4f448dc777f9e763dc8da6f638fd3da24d7cbe64db15791e4ec97b314a6'},
 'web_form.py': {'build_subscription': 'd9138bc2be4914a303a116b0fe0321eca8443b2a46147ba2335a5622c2305432'}}
INSPECT = {'match_time_preference': '2e21c6f1cb34a5300b194c59b167b52753e321f2d7e696685c153f64c98af93f',
 'parse_flight_time': '9a55d7e7d427adf2469b269546262ebc3d3264ec7f7cae4b7df537f1a4177297'}


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 1, 12, 0, tzinfo=tz)


def leg(unit, route_type, returning=False):
    dest = "KIX" if route_type == "international" else "PEK"
    origin, arrival = (dest, "PVG") if returning else ("PVG", dest)
    number = "MU502" if returning else "MU501"
    day = "2026-09-07" if returning else "2026-09-02"
    return {
        "flight_no": number, "flight_combo": number, "airline": "China Eastern",
        "price": unit, "currency": "CNY", "route_type": route_type,
        "source": "juhe", "data_source": "juhe", "cabin_class": "economy",
        "stops": 0, "layovers": [], "total_duration_min": 150,
        "departure_airport": origin, "arrival_airport": arrival, "departure_date": day,
        "departure_time": "13:00", "arrival_time": "15:30", "collected_at": "2026-09-01T11:00:00",
        "segments": [{"flight_no": number, "airline": "China Eastern", "dep_airport": origin,
                      "arr_airport": arrival, "dep_time": day + " 13:00", "arr_time": day + " 15:30",
                      "duration_min": 150}],
    }


def budget(maximum, max_scope, target, target_scope):
    return dict(max_budget=maximum, max_budget_scope=max_scope, budget_scope=max_scope,
                target_price=target, target_price_scope=target_scope, budget_strategy="explicit")


def notification(target, scope, *, maximum=3750, cap_scope=PP, unit=1600, passengers=None,
                 route_type="domestic", round_trip=True, empty=False, return_only=False):
    people = passengers or {"adult": 2}
    limits = budget(maximum, cap_scope, target, scope)
    sub = {"basic": {"route_type": route_type, "passenger_count": sum(people.values())},
           "preferences": {"passengers": people}, "constraints": limits}
    out = leg(unit, route_type)
    route = dict(limits, origin="PVG", destination=out["arrival_airport"],
                 route_type=route_type, depart_date=out["departure_date"], round_trip=round_trip)
    analysis = {"decision": {"conclusion": "can_watch", "confidence": "medium"}}
    if return_only:
        route.update(processing_phase="return_only", phase_label="返程(原去程计划出发日 08-31 已过)", original_outbound_date="2026-08-31",
                     return_date="2026-09-07")
        analysis["all_flights"] = [leg(unit, route_type, True)]
    elif round_trip:
        back = leg(unit, route_type, True)
        route["return_date"] = back["departure_date"]
        combo = {"outbound": out, "return": back, "outbound_price": unit,
                 "return_price": unit, "total_price": unit * 2}
        analysis["round_trip_analysis"] = {"top_combinations": [] if empty else [combo]}
        if empty:
            analysis["all_flights"] = [out]
    else:
        analysis["economy_recommendations"] = [out]
    return notifier.build_notification_payload(analysis, route_info=route, subscription=sub, price_history=[])


def analyze(adults, maximum):
    prefs = dict(budget(maximum, PP, 5000, ALL), passengers={"adult": adults}, route_type="domestic")
    legs = []
    for returning in (False, True):
        flight = leg(1600, "domestic", returning)
        legs.append(dict(all_flights=[flight], economy_recommendations=[flight],
                         user_preferences=prefs, route_type="domestic"))
    with patch.object(analyzer, "analyze_roundtrip_prices", wraps=analyzer.analyze_roundtrip_prices) as prices:
        result = analyzer.analyze_round_trip(*legs, target_price=5000, max_budget=maximum, emit_diagnostics=False)
    return result, prices.call_args.kwargs["target_price"]


def surfaces(payload):
    return {
        "email": notifier.render_email(deepcopy(payload))[1],
        "pushplus": pushplus_sections.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content,
        "detail": notifier.render_detail_html(deepcopy(payload)),
    }


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class MixedBudgetScopeContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root / "absent.yaml"))
        self.enterContext(patch.object(storage, "DB_PATH", root / "prices.db"))
        self.enterContext(patch.object(api_usage, "DEFAULT_USAGE_PATH", root / "usage.json"))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", root / "plans"))
        for name in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL", "httpx.post"):
            self.enterContext(patch(name, side_effect=AssertionError("R92 must remain offline")))

    def offline_quotes(self):
        for module in (analyzer, notifier):
            self.enterContext(patch.object(module, "datetime", FixedDatetime))
            self.enterContext(patch.object(module, "shanghai_today", return_value=FixedDatetime.now().date()))
        for name in ("get_last_push_price", "get_last_push_snapshot", "track_plan_status"):
            self.enterContext(patch.object(notifier, name, return_value={} if name == "track_plan_status" else None))
        self.enterContext(patch.object(plan_tracker, "load_pushed_plans", return_value={}))

    def assert_same_surfaces(self, actual, control, forbidden=()):
        expected = surfaces(control)
        for channel, text in surfaces(actual).items():
            self.assertTrue(text, channel)
            self.assertEqual(text, expected[channel], channel)
            for word in forbidden:
                self.assertNotIn(word, text, channel)

    def assert_budget_tag(self, payload, expected):
        tags = payload["recommended_plans"][0]["tags"]
        self.assertEqual(tags.split("|")[0].strip(), expected)
        self.assertNotIn("价格偏低", tags)

    def test_g01_two_adult_explicit_mixed_scope_above_target_matches_same_axis_control(self):
        self.offline_quotes()
        payload = notification(5000, ALL)
        self.assertEqual(payload["ideal_price"], 2500)
        result, target = analyze(2, 3750)
        self.assertEqual(target, 2500)
        self.assertEqual(result["decision_summary"]["price_judgment"], "在预算内但高于理想价")
        self.assertEqual(payload["purchase_budget_decision"]["status"], "within_budget")
        self.assertEqual(payload["budget_compare_scope"], "per_person_roundtrip")
        self.assertEqual(payload["target_compare_scope"], "all_passengers_roundtrip")
        self.assertEqual(payload["budget_compare_price"], 3200)
        self.assertEqual(payload["max_price"], 3750)
        self.assertEqual(payload["budget_input_ideal_price"], 5000)
        self.assertEqual(payload["target_price_pp_oneway"], 1250)
        self.assertEqual(payload["budget_gap"]["over_ideal"], 700)
        self.assertEqual(payload["action_range"]["current_label"], "仅刚需建议")
        self.assert_budget_tag(payload, "预算内")
        self.assert_same_surfaces(payload, notification(2500, PP),
                                  ("已进入理想入手区间", "进入你的理想入手区间", "价格偏低", "低于理想价"))

    def test_g02_international_and_domestic_passenger_fare_factors_convert_mixed_scopes_accurately(self):
        self.offline_quotes()
        for route, group, factor, total, target in (
            ("international", {"adult": 1, "child": 1}, 1.75, 5600, 4375),
            ("international", {"adult": 2, "child": 1, "elderly": 2}, 4.75, 15200, 11875),
            ("domestic", {"adult": 2, "child": 1, "infant": 1}, 2.6, 8320, 6500),
        ):
            payload = notification(target, ALL, passengers=group, route_type=route)
            self.assertEqual(payload["ideal_price"], 2500)
            self.assertEqual(pricing.passenger_rate_sum(group, route), factor)
            self.assertEqual(pricing.price_in_scope(1600, group, "all_passengers_roundtrip", route, True), total)
            self.assertEqual(payload["purchase_budget_decision"]["status"], "within_budget")
            self.assertEqual(payload["target_price_pp_oneway"], 1250)
            self.assertEqual(payload["budget_gap"]["over_ideal"], 700)
            self.assert_budget_tag(payload, "预算内")
            self.assert_same_surfaces(payload, notification(2500, PP, passengers=group, route_type=route))

    def test_g03_reverse_mixed_scope_all_max_and_per_person_target_aligns_below_and_above_ideal(self):
        self.offline_quotes()
        for route, people, unit, cap, target, total, status in (
            ("domestic", {"adult": 2}, 1200, 7500, 5000, 4800, "at_or_below_target"),
            ("domestic", {"adult": 2}, 1600, 7500, 5000, 6400, "within_budget"),
            ("international", {"adult": 1, "child": 1}, 1200, 6562.5, 4375, 4200, "at_or_below_target"),
        ):
            args = dict(route_type=route, passengers=people, unit=unit, maximum=cap, cap_scope=ALL)
            payload = notification(2500, PP, **args)
            self.assertEqual(payload["purchase_budget_decision"]["status"], status)
            self.assertEqual(payload["budget_compare_price"], total)
            self.assertEqual(payload["ideal_price"], target)
            self.assertEqual(payload["budget_input_ideal_price"], 2500)
            if total > target:
                self.assertEqual(payload["budget_gap"]["over_ideal"], 1400)
            self.assert_same_surfaces(payload, notification(target, ALL, **args))

    def test_g04_oneway_mixed_scopes_and_nested_preference_containers_stay_consistent(self):
        self.offline_quotes()
        payload = notification(2500, ALL, round_trip=False, maximum=1875)
        self.assertEqual(payload["ideal_price"], 1250)
        self.assertEqual(payload["purchase_budget_decision"]["status"], "within_budget")
        plan = payload["recommended_plans"][0]
        self.assertEqual(plan["tags"].split("|")[0].strip(), "中等")
        self.assertNotIn("接近理想", plan["tags"])
        self.assertNotIn("可购买前验证", plan["buy_condition"])
        self.assert_same_surfaces(payload, notification(1250, PP, round_trip=False, maximum=1875))
        args = dict(round_trip=False, maximum=3750, cap_scope=ALL, unit=1200)
        reverse = notification(1250, PP, **args)
        self.assertEqual(reverse["purchase_budget_decision"]["status"], "at_or_below_target")
        self.assertEqual(reverse["ideal_price"], 2500)
        control = notification(2500, ALL, **args)
        for item in (reverse, control):
            self.assertIn("≤¥1,260", item["recommended_plans"][0]["buy_condition"])
        self.assert_same_surfaces(reverse, control)

    def test_g05_unbounded_max_with_all_target_and_no_primary_reference_caliber_stay_honest(self):
        self.offline_quotes()
        payload = notification(5000, ALL, maximum=None)
        self.assertEqual(payload["purchase_budget_decision"]["status"], "above_target")
        self.assertEqual(payload["recommendation"], analyzer.ABOVE_TARGET_EXECUTION_COPY)
        self.assert_budget_tag(payload, "高于理想")
        self.assert_same_surfaces(payload, notification(2500, PP, maximum=None))
        reference = notification(5000, ALL, empty=True)
        self.assertFalse(reference["recommended_plans"])
        self.assertEqual(reference["ideal_price"], 2500)
        self.assertTrue(reference["candidate_price_summary"])
        body = notifier._email_no_primary_candidate_reference_body(reference)
        self.assertIn("理想入手价", body)
        row = body.split("理想入手价", 1)[1].split("</tr>", 1)[0]
        self.assertIn("¥2,500 单人往返", row)
        self.assertNotIn("全员往返", row)

    def test_g06_direct_combo_helpers_nonterminating_divisor_cabin_override_and_context_hygiene(self):
        self.offline_quotes()
        mixed = dict(budget(3750, PP, 5000, ALL), passengers={"adult": 2}, route_type="domestic")
        before = deepcopy(mixed)
        control = dict(mixed, target_price=2500, target_price_scope=PP)
        combo = {"total_price": 3200}
        self.assertEqual(notifier._combo_price_status(3200, mixed), " ✅ 预算内")
        self.assertEqual(notifier._combo_human_recommendation(combo, mixed),
                         notifier._combo_human_recommendation(combo, control))
        self.assertEqual(mixed, before)
        fallback = dict(mixed, **budget(4000, ALL, None, PP))
        self.assertEqual(notifier._execution_target_price({"price": 1600}, fallback, {}), 2000)
        _, same_axis = analyze(3, 3000)
        payload = notification(5000, ALL, passengers={"adult": 3}, maximum=3000)
        self.assertIsNotNone(same_axis)
        self.assertEqual(payload["ideal_price"], same_axis)
        for cabin in ("business_all", "mixed"):
            prefs = dict(mixed, cabin_arrangement=cabin)
            self.assertEqual(notifier._payload_budget_scopes({"constraints": prefs}), (ALL, ALL))
        for options in (dict(target=5000), dict(target=None), dict(target=5000, return_only=True)):
            notification(scope=ALL, **options)
            self.assertIsNone(notifier._ACTIVE_PAYLOAD_SUBSCRIPTION.get())
            self.assertIsNone(notifier._PENDING_BUDGET_COMPARE_SCOPE.get())
        tags = notifier._flight_status_tags({"price": 1600}, {"route_type": "domestic", "target_price": 2000})
        self.assertEqual(tags.split("|")[0].strip(), "接近理想")

    def test_g07_untouched_protected_modules_eof_newlines_and_ast_locks_hold(self):
        self.assertEqual(len(PROTECTED), 30)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(bytes([13, 10]), b"\n")
            self.assertEqual((len(raw), digest(raw)), expected, name)
        self.assertEqual(len(ENDINGS), 6)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(bytes([13, 10]), b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        self.assertEqual({k: len(v) for k, v in SCOPES.items()}, {
            "notifier.py": 13, "analyzer.py": 36, "main.py": 6, "web_form.py": 1, "atomic_json_store.py": 1,
        })
        for name, entries in SCOPES.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            nodes = ast.parse(source).body
            for fn, expected in entries.items():
                node, = [n for n in nodes if isinstance(n, ast.FunctionDef) and n.name == fn]
                self.assertEqual(digest(ast.get_source_segment(source, node).encode("utf-8")), expected, fn)
        self.assertEqual(len(INSPECT), 2)
        for fn, expected in INSPECT.items():
            self.assertEqual(digest(inspect.getsource(getattr(analyzer, fn)).encode("utf-8")), expected, fn)

    def test_g08_frozen_three_surfaces_form_baselines_normal_roundtrip_and_mixed_scope_storage_hold(self):
        from tests.test_return_phase_processing import BASELINE_NORMAL_SHA, ReturnPhaseProcessingTest

        fixture = json.loads((FIXTURES / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        expected = {
            "email": (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            "pushplus": (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            "detail": (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        }
        for channel, content in surfaces(fixture).items():
            raw = content.encode("utf-8")
            self.assertEqual((len(raw), digest(raw)), expected[channel])
        cases = json.loads((FIXTURES / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cases["scenarios"]), 11)
        for name, case in cases["scenarios"].items():
            for page in ("quick", "full"):
                form = MultiDict((key, str(v)) for key, values in case["form_input"].items()
                                 for v in (values if isinstance(values, list) else [values]))
                form["form_page"] = page
                normalized = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(normalized, case["normalized_subscription"], (name, page))
        self.assertEqual(BASELINE_NORMAL_SHA, "c7026374d8360b07faa053b401d8c91d28d0403bdc940f71827255863bab6210")
        result = unittest.TestResult()
        unittest.TestSuite([ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
        form = MultiDict(dict(origin_select="SHA", destination="PEK", round_trip="true",
                              depart_date="2026-06-26", return_date="2026-06-30", date_flexibility="0",
                              price_strategy="explicit", max_budget="7000", target_price="6000",
                              transfer_policy="reasonable", baggage="required", primary_goal="buy_timing",
                              travel_scenario="business", companions="solo", notification_method="pushplus",
                              notification_frequency="important_only", monitor_mode="precise",
                              max_budget_scope=PP, target_price_scope=ALL, adult_count="2",
                              child_count="1", elderly_count="0", infant_count="0"))
        saved = web_form.build_subscription(form)
        for name in ("constraints", "hard_constraints", "soft_preferences"):
            self.assertEqual(saved[name]["budget_scope"], PP)
            self.assertEqual(saved[name]["max_budget_scope"], PP)
            self.assertEqual(saved[name]["target_price_scope"], ALL)
