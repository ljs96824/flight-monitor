"""R93: an inferred cap belongs to the target's scope until explicitly replaced."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime
import hashlib
from html.parser import HTMLParser
import importlib
import inspect
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

import analyzer
import api_usage
import config_loader
import form_structure
import main
import notifier
import plan_tracker
import pricing
import pushplus_sections
import storage
from subscription_repository import SubscriptionRepository
import web_form
from web_test_utils import enable_csrf


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
OWNER = web_form.LOCAL_OWNER_ID
SOURCE = "max_budget_source"
AUTO = "auto_derived_from_target"
CONTAINERS = ("constraints", "hard_constraints", "soft_preferences")
PP = "per_person"
ALL = "all"
SCOPE_KEYS = ("budget_scope", "max_budget_scope", "target_price_scope")
PROTECTED = {'analyzer.py': (585242, 'b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae'),
 'api_usage.py': (28180, '2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b'),
 'atomic_json_store.py': (11481, '1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71'),
 'cabin_allocation.py': (7001, '4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc'),
 'companion_constraints.py': (3037, 'a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b'),
 'config_loader.py': (8088, '198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0'),
 'constraint_fingerprint.py': (11459, 'b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9'),
 'constraint_summary.py': (3595, 'ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b'),
 'delivery_receipts.py': (32483, '387b229c93f05e05ac94b17485fc01121442276505d810a5316e769ea3103090'),
 'detail_access.py': (2111, 'bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01'),
 'domestic_fare_rules.py': (8262, '73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44'),
 'email_notifier.py': (12567, '9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89'),
 'form_concepts.py': (37206, 'cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6'),
 'form_pages.py': (77998, 'f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02'),
 'main.py': (199087, '933df9f07681b681c64eaf744b779c78a25569907a092846e5e95108a9de326d'),
 'mixed_cabin.py': (12079, 'cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2'),
 'notification_config.py': (1941, 'df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452'),
 'notifier.py': (682218, 'e6433d111f389497f5f1b3f470893f63656e320219fef5394440ed5ccf473c36'),
 'plan_tracker.py': (47076, 'b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11'),
 'price_estimator.py': (24491, '9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f'),
 'pricing.py': (5055, 'fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390'),
 'pushplus_sections.py': (7095, 'abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2'),
 'runtime_backup.py': (47264, '9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb'),
 'runtime_restore.py': (37529, 'd966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1'),
 'storage.py': (47792, '551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3'),
 'subscription_preflight.py': (5492, 'e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6'),
 'test_same_day_business_mode.py': (77107, '066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd'),
 'tests/fixtures/form_normalization_baseline_v1.json': (180179,
                                                        '88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9'),
 'tests/fixtures/frozen_email/economy_payload.json': (168149,
                                                      '85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b')}
ENDINGS = {'analyzer.py': 7,
 'delivery_receipts.py': 1,
 'detail_access.py': 1,
 'form_pages.py': 1,
 'form_structure.py': 1,
 'main.py': 1,
 'notifier.py': 18,
 'runtime_backup.py': 1,
 'subscription_repository.py': 1,
 'web_form.py': 1}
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
 'form_structure.py': {'_resolve_form_origin': 'd8a980fe266ee032553cd387c30a9f78306fc0d7d315c03421ee397df26280b3',
                       '_route_summary': '39164ccfd5c846a62a2cf3060fed94e5e8dcef9f00ee750d3dd31f03f4be40bc',
                       '_short_transfer_value': '662f836b02e44eedee9956ccc4e046da1cb414ebc921adb8800660905b01cccc'},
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
 'web_form.py': {'_is_valid_quick_update': '5d27659ebb3c0a349c9cab54efec87a5f94d52791d142d50696befe6424a46aa',
                 '_normalize_custom_window_pair': 'f1e564828b92940b641ee8e20ed9143030a828704d3064a48ad5437fe995d6b2',
                 '_parse_clock_bound': '628b5b72e3a74931d405002369dd7d0c0a7925392a35855bff8725551f7a0716',
                 '_parse_iso_calendar_date': '301094a3ba1b8d1c01e7b92b3ecaa6bc7e73e88fa3e7c93028eea72e54879220',
                 'early_morning_allowed_from_windows': 'f58594db04926544b83c0b0eedce4dee1e31a9b0cd45d0bc2521720bbc98f81c',
                 'parse_count_alias': 'e8fb2db431937ceb071e04eef4056b6f78e138028a502b2bbb4c105e861ddbba',
                 'parse_int': '1232a68eb11953ca7f94bb776c939a303867ec2e8e9d57aa09ea6acc1305ab2f',
                 'parse_short_transfer_limit': '6a40ee28123e832fac13a624b2060be9566c17587b30bcb3ece15cadd9aa458e',
                 'parse_strict_non_negative_int': 'deeb360b191321220b87f2f70e3bf5e8568660559a0f50dd76d29c99d999bc91',
                 'precise_window': '17ee3c198fb793e8b30411a2301fa8fe730f37e807aa6a6bcefd54c39d96ea28',
                 'quick_update_subscription': '84a39f85a119063e6ba76914d71d21205586271c9b7ac20bf6f168b4174c10a1',
                 'update_subscription_preference': 'b9040b59bcf840b4e8cf6be7ac9b4baf9ddac32d29d7698cd33d3d9a991e3f76'}}
INSPECT = {'match_time_preference': '2e21c6f1cb34a5300b194c59b167b52753e321f2d7e696685c153f64c98af93f',
 'parse_flight_time': '9a55d7e7d427adf2469b269546262ebc3d3264ec7f7cae4b7df537f1a4177297'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fields(values):
    result = MultiDict()
    for name, value in values.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                result.add(name, "true" if item is True else str(item))
    return result


def form(**changes):
    data = dict(form_page="full", monitor_mode="precise", origin_select="PVG", destination="PEK",
                depart_date="2026-09-02", return_date="2026-09-07", round_trip="true",
                price_strategy="explicit", max_budget="", target_price="5000",
                max_budget_scope=PP, target_price_scope="total", transfer_policy="reasonable",
                travel_scenario="tourism", adult_count="2", passenger_count="2",
                notification_method="pushplus", notification_frequency="important_only")
    data.update(changes)
    return fields(data)


class EditForm(HTMLParser):
    """Read submitted controls and first-paint summaries, ignoring other forms and JS."""

    def __init__(self, html):
        super().__init__()
        self.values = MultiDict()
        self.options = {}
        self.summaries = {}
        self.inside = False
        self.select = self.summary = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("id") == "subscription-form"
        if not self.inside:
            return
        name = a.get("name")
        if tag == "input" and name and "disabled" not in a:
            if a.get("type") not in ("checkbox", "radio") or "checked" in a:
                self.values.add(name, a.get("value", ""))
        elif tag == "select":
            self.select = name
            self.options[name] = []
        elif tag == "option" and self.select:
            self.options[self.select].append((a["value"], "selected" in a))
            if "selected" in a:
                self.values.add(self.select, a["value"])
        elif tag == "span":
            for key in ("data-section-summary", "data-confirm-summary"):
                if a.get(key) == "budget":
                    self.summary = key

    def handle_data(self, data):
        if self.summary:
            self.summaries[self.summary] = data.strip()

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = None
        elif tag == "span":
            self.summary = None


class QuoteClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 1, 12, tzinfo=tz)


def flight(origin, dest, number, day, price):
    return {
        "flight_combo": number, "airline": "China Eastern", "price": price,
        "currency": "CNY", "source": "juhe", "data_source": "juhe",
        "cabin_class": "economy", "stops": 0, "total_duration_min": 150,
        "departure_airport": origin, "arrival_airport": dest,
        "departure_date": day, "departure_time": "13:00", "arrival_time": "15:30",
        "segments": [{"flight_no": number, "airline": "China Eastern",
                      "dep_airport": origin, "arr_airport": dest,
                      "dep_time": day + " 13:00", "arr_time": day + " 15:30",
                      "duration_min": 150}],
        "layovers": [], "collected_at": "2026-10-02T16:00:00",
    }


def surfaces(payload):
    return {
        "email": notifier.render_email(deepcopy(payload))[1],
        "pushplus": pushplus_sections.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content,
        "detail": notifier.render_detail_html(deepcopy(payload)),
    }


def quote(normal, unit):
    route_type = normal["route_type"]
    people = normal["soft_preferences"]["passengers"]
    budget = {key: normal[key] for key in (*SCOPE_KEYS, "max_budget", "target_price")}
    budget["budget_strategy"] = "explicit"
    prefs = dict(budget, passengers=people, route_type=route_type)
    dest = "KIX" if route_type == "international" else "PEK"
    legs = []
    for origin, arrival, number, date in (
        ("PVG", dest, "MU501", normal["depart_date"]), (dest, "PVG", "MU502", normal["return_date"]),
    ):
        f = flight(origin, arrival, number, date, unit)
        f.update(flight_no=number, route_type=route_type, collected_at="2026-09-01T11:00:00")
        legs.append(dict(all_flights=[f], economy_recommendations=[f], user_preferences=prefs, route_type=route_type))
    result = analyzer.analyze_round_trip(*legs, target_price=budget["target_price"],
                                         max_budget=budget["max_budget"], emit_diagnostics=False)
    route = dict(budget, origin="PVG", destination=dest, route_type=route_type,
                 depart_date=normal["depart_date"], return_date=normal["return_date"], round_trip=True)
    analysis = {"decision": {"conclusion": "can_watch", "confidence": "medium"},
                "round_trip_analysis": result}
    payload = notifier.build_notification_payload(analysis, route_info=route, subscription=normal, price_history=[])
    return result, payload


class DerivedBudgetContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "subscriptions.json"
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        for name in ("socket.create_connection", "socket.socket.connect", "smtplib.SMTP", "smtplib.SMTP_SSL", "httpx.post"):
            self.enterContext(patch(name, side_effect=AssertionError("R93 offline: " + name)))
        for module, key, path in (
            (config_loader, "RUNTIME_CONFIG_PATH", "absent.yaml"), (storage, "DB_PATH", "prices.db"),
            (api_usage, "DEFAULT_USAGE_PATH", "usage.json"), (plan_tracker, "DEFAULT_DATA_DIR", "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", "feedback.json"), (web_form, "SUBSCRIPTIONS_PATH", "subscriptions.json"),
        ):
            self.enterContext(patch.object(module, key, self.root / path))
        self.enterContext(patch.object(web_form, "start_background_collection", return_value=None))
        self.enterContext(patch.object(web_form, "safe_log"))
        self.enterContext(patch.dict(web_form.app.config, TESTING=True))
        self.client = web_form.app.test_client()
        enable_csrf(self.client)
        self.repo = SubscriptionRepository(self.path)

    def offline_quotes(self):
        for module in (analyzer, notifier):
            self.enterContext(patch.object(module, "datetime", QuoteClock))
            self.enterContext(patch.object(module, "shanghai_today", return_value=QuoteClock.now().date()))
        for name in ("get_last_push_price", "get_last_push_snapshot", "track_plan_status"):
            self.enterContext(patch.object(notifier, name, return_value={} if name == "track_plan_status" else None))
        self.enterContext(patch.object(plan_tracker, "load_pushed_plans", return_value={}))

    def assert_source(self, sub, derived):
        self.assertNotIn(SOURCE, sub)
        for key in CONTAINERS:
            if derived:
                self.assertEqual(sub[key].get(SOURCE), AUTO, key)
            else:
                self.assertNotIn(SOURCE, sub[key], key)

    def assert_auto(self, sub, amount, scope):
        for key in CONTAINERS:
            self.assertEqual(sub[key]["max_price" if key == "constraints" else "max_budget"], amount)
            self.assertEqual(tuple(sub[key][n] for n in SCOPE_KEYS), (scope,) * 3)
        self.assert_source(sub, True)

    def preview(self, data):
        response = self.client.post("/defaults_preview", data=data)
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertTrue(result["ok"], result.get("error"))
        return result

    def disk(self, uid):
        items = json.loads(self.path.read_text(encoding="utf-8"))
        matching = [x for x in items if x["subscription_id"] == uid]
        self.assertEqual(len(matching), 1)
        return matching[0]

    def save(self, data, uid=None):
        response = self.client.post("/subscribe", data=data)
        self.assertEqual(response.status_code, 302)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        uid = uid or saved[-1]["subscription_id"]
        self.assertIn(uid, response.location)
        return self.disk(uid)

    def edit(self, uid):
        response = self.client.get("/settings?edit=" + uid)
        self.assertEqual(response.status_code, 200)
        page = EditForm(response.get_data(as_text=True))
        self.assertEqual(page.values.get("subscription_index"), uid)
        self.assertNotIn(SOURCE, page.values)
        return page

    def assert_quotes(self, data, target, scope, factor, cap):
        built = web_form.build_subscription(data)
        self.assert_auto(built, cap, scope)
        saved = self.save(data)
        self.assert_auto(saved, cap, scope)
        normal = main.normalize_subscription(built)
        self.assert_auto(normal, cap, scope)
        self.assertEqual(tuple(normal[key] for key in SCOPE_KEYS), (scope,) * 3)
        self.assertEqual((normal["target_price"], normal["max_budget"]), (target, cap))
        people = normal["soft_preferences"]["passengers"]
        self.assertEqual(pricing.passenger_rate_sum(people, normal["route_type"]), factor)
        preview = self.preview(data)
        label = "全员" if scope == ALL else "单人"
        self.assertEqual(preview["station_summaries"]["budget"], f"最高¥{cap}({label}·自动推导) · 理想¥{target}")
        expected = (f"最高可接受价¥{cap:,}(全员往返)" if scope == ALL else
                    f"最高可接受价¥{cap * factor:,.0f}(全员,=单人¥{cap:,}×{factor:g})")
        self.assertIn(expected, preview["constraint_summary_text"])
        explicit = data.copy()
        explicit["max_budget"], explicit["max_budget_scope"] = str(cap), data["target_price_scope"]
        control = main.normalize_subscription(web_form.build_subscription(explicit))
        self.assert_source(control, False)
        for unit, status, judgment in ((2600, "over_budget", "超出预算"), (1600, "within_budget", "在预算内但高于理想价")):
            total = unit * 2 * factor
            amount = total if scope == ALL else unit * 2
            result, payload = quote(normal, unit)
            self.assertEqual(result["budget_price_compare"], amount)
            self.assertEqual(result["decision_summary"]["price_judgment"], judgment)
            self.assertEqual(payload["purchase_budget_decision"]["status"], status)
            self.assertEqual((payload["budget_compare_price"], payload["max_price"]), (amount, cap))
            self.assertIs(payload["budget_gap"]["is_over_budget"], status == "over_budget")
            self.assertEqual(payload["budget_gap"]["over_ideal"], amount - target)
            _, other = quote(control, unit)
            expected_surfaces = surfaces(other)
            for channel, text in surfaces(payload).items():
                self.assertTrue(text, channel)
                self.assertEqual(text, expected_surfaces[channel], channel)
                if status == "within_budget":
                    self.assertNotIn("已进入理想入手区间", text)

    def test_g01_two_adult_10400_and_6400_blank_max_budget_invariance_across_all_surfaces(self):
        self.offline_quotes()
        for target, axis, scope, cap in ((5000, "total", ALL, 7500), (2500, PP, PP, 3750)):
            for page, mode in (("quick", "quick"), ("full", "precise")):
                for choice in (PP, "total", ALL, ""):
                    data = form(form_page=page, monitor_mode=mode, target_price=target,
                                target_price_scope=axis, max_budget_scope=choice)
                    self.assert_quotes(data, target, scope, 2, cap)
        for choice in ("total", "all", PP, ""):
            data = form(target_price_scope=None, max_budget="0", max_budget_scope=choice, budget_scope="total")
            self.assert_auto(web_form.build_subscription(data), 7500, PP)
            self.assertEqual(self.preview(data)["station_summaries"]["budget"], "最高¥7500(单人·自动推导) · 理想¥5000")

    def test_g02_multi_passenger_fare_factors_and_oneway_preview_constraint_caliber_align(self):
        self.offline_quotes()
        for destination, adults, elderly, infants, factor, ideal in (
            ("KIX", 1, 0, 0, 1.75, 4375), ("KIX", 2, 2, 0, 4.75, 11875), ("PEK", 2, 0, 1, 2.6, 6500),
        ):
            for axis, cap_axis, scope, target in (("total", PP, ALL, ideal), (PP, "total", PP, 2500)):
                data = form(destination=destination, adult_count=adults, child_count=1, elderly_count=elderly,
                            infant_count=infants, target_price=target, target_price_scope=axis, max_budget_scope=cap_axis)
                self.assert_quotes(data, target, scope, factor, round(target * 1.5))
        one_way = form(round_trip="false", return_date="", target_price="2500")
        text = self.preview(one_way)["constraint_summary_text"]
        self.assertIn("最高可接受价¥3,750(全员单程)", text)
        self.assertNotIn("全员往返", text)
        self.assertNotIn("单人¥", text)

    def test_g03_settings_edit_reload_projects_blank_auto_cap_clean_total_option_and_repost_transitions(self):
        first = self.save(form())
        uid = first["subscription_id"]
        page = self.edit(uid)
        self.assertEqual(page.values.get("max_budget"), "")
        for field in ("max_budget_scope", "target_price_scope"):
            self.assertEqual(page.options[field], [(PP, False), ("total", True)])
        for key in ("data-section-summary", "data-confirm-summary"):
            self.assertEqual(page.summaries[key], "最高¥7500(全员·自动推导) · 理想¥5000")
        self.assert_auto(self.save(page.values, uid), 7500, ALL)
        for target, scope, cap in (("4000", "total", 6000), ("2500", PP, 3750)):
            data = self.edit(uid).values
            self.assertEqual(data["max_budget"], "")
            data["target_price"], data["target_price_scope"] = target, scope
            self.assert_auto(self.save(data, uid), cap, ALL if scope == "total" else PP)
        data = self.edit(uid).values
        data["max_budget"] = "8000"
        self.assert_source(self.save(data, uid), False)
        self.assertEqual(self.edit(uid).values["max_budget"], "8000")
        for strategy in ("auto_judge", "low_price_alert"):
            data = form(subscription_index=uid)
            self.assert_auto(self.save(data, uid), 7500, ALL)
            edited = self.edit(uid).values
            edited["price_strategy"] = strategy
            saved = self.save(edited, uid)
            self.assert_source(saved, False)
            self.assertIsNone(saved["hard_constraints"]["max_budget"])
        self.assertEqual(len(self.repo.list_for_owner(OWNER)), 1)

    def test_g04_legacy_stored_15x_records_and_explicit_mixed_scopes_never_guessed_or_rewritten(self):
        legacy = []
        for i, axis in enumerate((PP, "total")):
            item = web_form.build_subscription(form(max_budget="7500", max_budget_scope=axis))
            item["subscription_id"] = f"123e4567-e89b-42d3-a456-42661417412{i}"
            self.assert_source(item, False)
            legacy.append(item)
        self.path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        for item, axis in zip(legacy, (PP, "total")):
            uid = item["subscription_id"]
            before = self.path.read_bytes()
            self.assertIn(item, self.repo.list_for_owner(OWNER))
            stored = self.repo.get(OWNER, uid)
            self.assertEqual(stored, item)
            migrated, _ = web_form.migrate_subscription_defaults([stored])
            normal = main.normalize_subscription(migrated[0])
            self.assert_source(normal, False)
            values = form_structure.subscription_to_form_values(normal)
            self.assertEqual((values["max_budget"], values["max_budget_scope"]), (7500, axis))
            self.assertEqual(values["target_price_scope"], "total")
            page = self.edit(uid)
            self.assertEqual(page.values["max_budget"], "7500")
            self.assertEqual(page.values["max_budget_scope"], axis)
            self.assertEqual(page.values["target_price_scope"], "total")
            self.assertEqual(self.path.read_bytes(), before)
            saved = self.save(page.values, uid)
            self.assert_source(saved, False)
            hard = saved["hard_constraints"]
            self.assertEqual((hard["max_budget"], hard["max_budget_scope"], hard["target_price_scope"]),
                             (7500, PP if axis == PP else ALL, ALL))
        mixed = form(max_budget="3750")
        self.assertEqual(form_structure._budget_summary(mixed), "最高¥3750(单人) · 理想¥5000(全员)")
        saved = self.save(mixed)
        self.assert_source(saved, False)
        self.offline_quotes()
        _, payload = quote(main.normalize_subscription(saved), 1600)
        self.assertEqual((payload["ideal_price"], payload["budget_compare_price"]), (2500, 3200))
        self.assertEqual(payload["purchase_budget_decision"]["status"], "within_budget")
        forged = self.save(form(max_budget="7500", max_budget_source=AUTO))
        self.assert_source(forged, False)
        self.assertEqual(self.edit(forged["subscription_id"]).values["max_budget"], "7500")

    def test_g05_repository_update_preserves_provenance_on_unrelated_patches_and_clears_on_budget_patches(self):
        seed = web_form.build_subscription(form(max_budget="7500", max_budget_scope="total"))
        for key in CONTAINERS:
            seed[key][SOURCE] = AUTO
        uid = self.repo.create(OWNER, seed)["subscription_id"]
        for delta in ({"notification_goals": {"method": "email", "email": "a@example.invalid"}},
                      {"hard_constraints": {"transfer_policy": "direct_only"}}):
            self.repo.update(OWNER, uid, delta)
            self.assert_source(self.disk(uid), True)
        for field, value in (("time_preference", "daytime"), ("airline_policy", "prefer_full_service"),
                             ("refund_flexibility", "required"), ("accept_self_transfer", "false")):
            r = self.client.post(f"/subscriptions/{uid}/quick-update", data={"field": field, "value": value})
            self.assertEqual(r.status_code, 302)
            self.assert_source(self.disk(uid), True)
        for delta in ({"hard_constraints": {"max_budget": 8000}}, {"constraints": {"max_price": 8000}},
                      {"soft_preferences": {"max_budget": 8000}}, {"hard_constraints": {"target_price": 4000}},
                      {"hard_constraints": {"max_budget_scope": PP}}, {"hard_constraints": {"budget_strategy": "auto_judge"}},
                      {"max_budget": 8000}, {SOURCE: None}, {"constraints": {SOURCE: ""}},
                      {"hard_constraints": {}, "soft_preferences": {}, "notification_goals": {}}):
            other = self.repo.create(OWNER, seed)["subscription_id"]
            self.repo.update(OWNER, other, delta)
            self.assert_source(self.disk(other), False)
            self.repo.update(OWNER, other, {SOURCE: AUTO})
            self.assert_source(self.disk(other), True)
            self.assertNotIn(SOURCE, form_structure.subscription_to_form_values(self.disk(other)))

    def test_g06_cabin_arrangement_all_scope_override_and_non_derived_strategy_boundaries(self):
        for cabin in ("business_all", "mixed"):
            extra = {"cabin_allocation_ui": "types", "cabin_business_types": ["adult"]} if cabin == "mixed" else {}
            data = form(cabin_arrangement=cabin, target_price="6000", target_price_scope=PP,
                        adult_count="2", child_count="1", **extra)
            saved = self.save(data)
            self.assert_auto(saved, 9000, ALL)
            self.assertEqual(form_structure._budget_summary(data), "最高¥9000(全员·自动推导) · 理想¥6000")
            page = self.edit(saved["subscription_id"])
            self.assertEqual((page.values["max_budget"], page.values["max_budget_scope"]), ("", "total"))
        for strategy, target in (("auto_judge", "5000"), ("low_price_alert", "5000"), ("explicit", "")):
            data = form(price_strategy=strategy, target_price=target)
            saved = self.save(data)
            self.assertIsNone(saved["hard_constraints"]["max_budget"])
            self.assert_source(saved, False)
            expected = "进入低价区提醒" if strategy == "low_price_alert" else "自动判断(单人口径)"
            self.assertEqual(form_structure._budget_summary(data), expected)

    def test_g07_untouched_protected_modules_eof_newlines_and_ast_inspect_locks_hold(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), len(INSPECT)), (29, 10, 2))
        for path, lock in PROTECTED.items():
            data = (ROOT / path).read_bytes().replace(bytes([13, 10]), bytes([10]))
            self.assertEqual((len(data), digest(data)), lock, path)
        for path, count in ENDINGS.items():
            data = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(len(data) - len(data.rstrip(chr(10))), count, path)
        self.assertEqual({k: len(v) for k, v in SCOPES.items()}, {
            "notifier.py": 13, "analyzer.py": 36, "main.py": 6, "atomic_json_store.py": 1,
            "web_form.py": 12, "form_structure.py": 3,
        })
        for path, locks in SCOPES.items():
            source = (ROOT / path).read_text(encoding="utf-8-sig")
            nodes = ast.parse(source).body
            for name, expected in locks.items():
                node, = [n for n in nodes if isinstance(n, ast.FunctionDef) and n.name == name]
                self.assertEqual(digest(ast.get_source_segment(source, node).encode("utf-8")), expected, name)
        for name, expected in INSPECT.items():
            self.assertEqual(digest(inspect.getsource(getattr(analyzer, name)).encode("utf-8")), expected)

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_hold(self):
        fixture = json.loads((FIXTURES / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        expected = {
            "email": (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            "pushplus": (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            "detail": (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        }
        for channel, text in surfaces(fixture).items():
            raw = text.encode("utf-8")
            self.assertEqual((len(raw), digest(raw)), expected[channel])
        cases = json.loads((FIXTURES / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cases["scenarios"]), 11)
        for name, case in cases["scenarios"].items():
            for page in ("quick", "full"):
                data = fields(case["form_input"])
                data["form_page"] = page
                normalized = main.normalize_subscription(web_form.build_subscription(data))
                self.assertEqual(normalized, case["normalized_subscription"], (name, page))
                values = form_structure.subscription_to_form_values(normalized)
                rebuilt = main.normalize_subscription(web_form.build_subscription(fields(values)))
                self.assertEqual(rebuilt, normalized, (name, page))
        self.assert_normal_roundtrip()

    def assert_normal_roundtrip(self):
        # Replay the ordinary round trip independently of the historical test modules.
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 9, 30, 16, tzinfo=tz)

        for module in (main, notifier, analyzer, plan_tracker):
            self.enterContext(patch.object(module, "datetime", Clock))
        for name in ("analyzer", "collection_plan", "subscription_preflight",
                     "sources.juhe_source", "notifier", "price_calendar"):
            module = importlib.import_module(name)
            self.enterContext(patch.object(module, "shanghai_today", return_value=Clock.now().date()))
            if name in ("subscription_preflight", "sources.juhe_source", "price_calendar"):
                self.enterContext(patch.object(module, "datetime", Clock))
        uid = "00000000-0000-4000-8000-000000000048"
        sub = dict(id=uid, origin="SHA", destination="OSA", origin_type="city", destination_type="city",
                   origin_airports=["PVG"], origin_airports_active=["PVG"],
                   destination_airports=["KIX"], destination_airports_active=["KIX"],
                   depart_date="2026-10-01", return_date="2026-10-06", round_trip=True, date_flexibility=0,
                   return_date_flexibility=0, route_type="international", cabin_classes=["economy"],
                   mode="balanced", passenger_count=1, return_departure_slots=["afternoon"],
                   return_arrival_slots=["afternoon"], hard_constraints=dict(round_trip=True, return_date="2026-10-06"),
                   soft_preferences={}, preferences={"passengers": {"adult": 1}},
                   notification_goals={"method": "both", "email": "offline@example.invalid"})
        record = dict(payloads=[], pages=[], emails=[], pushes=[], events=[])

        def collect(agg, origins, destinations, day, **kwargs):
            number = "MU101" if origins == ["PVG"] else "MU102"
            return dict(flights=[flight(origins[0], destinations[0], number, day, 1200)],
                        collected_at="2026-10-02T16:00:00", price_insights={}, source_stats={}, source_errors=[],
                        collection_freshness=[{"source": "juhe", "cache_status": "fresh"}])

        def page(detail_id, html, payload):
            record["payloads"].append(deepcopy(payload))
            record["pages"].append((detail_id, html))
            record["events"].append("page")
            return True

        def email(*args):
            record["emails"].append(args)
            record["events"].append("email-accepted")
            return True

        def push(content, title):
            record["pushes"].append((title, str(content)))
            record["events"].append("push-accepted")
            return True

        save = notifier.save_pushed_plans

        def save_plans(*args, **kwargs):
            record["events"].append("plans-saved")
            return save(*args, **kwargs)

        for name, result in {
            "_shanghai_today": Clock.now().date(), "build_default_sources": ([], []),
            "FlightAggregator": SimpleNamespace(last_source_errors=[]),
            "get_constraint_epoch_boundary": None, "get_constraint_history_limit": 14,
            "get_previous_snapshot_prices": {}, "get_lowest_price_history": [],
            "save_raw_response": None, "save_flight_details": None, "save_roundtrip_snapshot": None,
            "get_roundtrip_price_history": [], "collect_nearby_dates": [], "_notification_tcurve": {},
            "_notification_forecast": {}, "_notification_provenance_context": {}, "feedback_acknowledgement": None,
        }.items():
            self.enterContext(patch.object(main, name, return_value=result))
        for name in ("get_last_push_price", "get_last_push_snapshot", "save_last_push_price", "save_push_snapshot"):
            self.enterContext(patch.object(notifier, name, return_value=None))
        self.enterContext(patch.object(notifier, "save_pushed_plans", side_effect=save_plans))
        self.enterContext(patch.multiple(main, collect_for_airport_matrix=collect, delivery_payload_with_detail_token=deepcopy,
                                         _save_result_for_page=page, send_email=email, send=push,
                                         render_email=notifier.render_email))
        self.assertTrue(main._process_subscription_locked(sub, ensure_db=False, manage_collection_round=False,
                                                          collection_round_id="synthetic-return-phase"))
        self.assertEqual(record["events"], ["page", "email-accepted", "push-accepted", "plans-saved"])
        record["saved_plans"] = plan_tracker._storage_path(uid).read_text(encoding="utf-8")
        raw = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        self.assertEqual(digest(raw), "c7026374d8360b07faa053b401d8c91d28d0403bdc940f71827255863bab6210")
