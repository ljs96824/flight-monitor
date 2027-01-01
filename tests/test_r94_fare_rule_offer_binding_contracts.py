"""R94: a flight number is not proof of a fare entitlement."""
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
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

import analyzer
import api_usage
import collector
import config_loader
import form_structure
import main
import notifier
import plan_tracker
import storage
import web_form
from request_cache import cache_key
from sources.aggregator import FlightAggregator
from sources.duffel_source import DuffelSource


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
OUT = ("PVG", "KIX", "2026-10-06", "501", 800)
BACK = ("KIX", "PVG", "2026-10-10", "502", 850)
PENDING_BAG = "行李:权益未确认(支付页核实)"
PENDING_RULE = "退改:资格待确认(支付页核实)"
FALSE_CLAIMS = ("免费退改", "免费改签", "免费退票", "不含免费托运", "不含托运", "已含托运", "不可改签", "不可退票")
CROSS = ("flight_number_match_only", "cross_offer", "unmatched")
PROTECTED = {'sources/aggregator.py': (68214, '3ee9fa95fecd10ffb00f40d5ad36c5231245e6a5d5b944b82327fd1778cfa6ad'),
 'sources/fare_rules.py': (3669, 'c7b0da8c0054b01019af3088fb8630949edccbc2490955fdb65dece6738af916'),
 'sources/juhe_source.py': (21312, '1969a55d15947c31edac73134735e18727bdb3a89b06f8aa9797beaa5b6eff3d'),
 'analyzer.py': (585242, 'b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae'),
 'collector.py': (20050, 'f77a1e1b534781eabf005f6c8cba602933de795ab90f50384e0d97a49dee030b'),
 'main.py': (196457, 'ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26'),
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
 'delivery_receipts.py': (28106, 'e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d'),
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
 'web_form.py': 1,
 'sources/duffel_source.py': 1}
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
SECTIONS = ('header',
 'current_judgment',
 'current_price',
 'primary_plan_head',
 'reminder_reason',
 'purchase_condition',
 'next_steps',
 'primary_plan',
 'main_risk',
 'calendar',
 'source_price_details',
 'technical_links',
 'data_freshness',
 'detail_link',
 'disclaimer')


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 30, 12, tzinfo=tz)


def fields(values):
    result = MultiDict()
    for name, value in values.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                result.add(name, "true" if item is True else str(item))
    return result


def offer(leg, passengers, permission=True, penalty=0):
    origin, dest, day, number, price = leg
    segment = {
        "marketing_carrier": ({"iata_code": "MU", "name": "China Eastern"} if leg == OUT else
                              {"iata_code": "JL", "name": "Japan Airlines"}),
        "marketing_carrier_flight_number": number,
        "origin": {"iata_code": origin}, "destination": {"iata_code": dest},
        "departing_at": day + "T10:00:00", "arriving_at": day + "T13:00:00",
        "duration": "PT3H",
    }
    if passengers is not None:
        segment["passengers"] = passengers
    record = {"total_amount": str(price + 500), "total_currency": "CNY",
              "slices": [{"segments": [segment]}]}
    if permission is not None:
        term = {"allowed": permission, "penalty_currency": "CNY"}
        if penalty is not None:
            term["penalty_amount"] = str(penalty)
        record["conditions"] = {"change_before_departure": term, "refund_before_departure": term}
    return DuffelSource()._parse_offer(record)


def collect(leg, rich, reverse=False):
    origin, dest, day, number, price = leg
    rows = [rich]
    juhe = {key: deepcopy(rich[key]) for key in ("segments", "airline", "total_duration_min", "stops")}
    rows.append(dict(juhe, source="juhe", data_source="juhe", price=price,
                     flight_combo=("MU" if leg == OUT else "JL") + number, cabin_class="economy", currency="CNY"))
    if reverse:
        rows.reverse()
    sources = [SimpleNamespace(name=row["source"]) for row in rows]
    results = [dict(flights=[row], source=row["source"], source_status="success",
                    collection_state="fresh", collected_at="2026-09-30T12:00:00+08:00") for row in rows]
    outcomes = [SimpleNamespace(request_key=cache_key(src, origin, dest, day),
                                execution_status="success", result=result)
                for src, result in zip(sources, results)]
    agg = FlightAggregator([s for s in sources if s.name == "juhe"],
                           [s for s in sources if s.name == "duffel"], route_type="international")
    result = agg.collect_from_outcomes(origin, dest, day, outcomes, cabin_classes=["economy"])
    return result["flights"][0], agg._merge_flights(results)[0]


def analyze(row):
    flight = collector._normalize_detail_flight(row)
    return analyzer.analyze_all_flights([flight], user_preferences={
        "need_baggage": "optional", "route_type": "international",
    })


def payload(outbound, inbound=None):
    route = dict(origin="PVG", destination="KIX", route_type="international",
                 depart_date=OUT[2], round_trip=inbound is not None)
    analysis = deepcopy(outbound)
    if inbound is not None:
        route["return_date"] = BACK[2]
        analysis["round_trip_analysis"] = analyzer.analyze_round_trip(
            outbound, inbound, emit_diagnostics=False)
    else:
        # Include the low-price comparison row, where the detailed refund line is rendered.
        analysis["excluded_flights"] = [dict(analysis["all_flights"][0], flight_combo="MU999",
                                             price=600, reason="不符合出发时间要求")]
    return notifier.build_notification_payload(
        analysis, route_info=route, subscription=dict(route, id="r94", need_baggage="optional"),
        price_history=[])


def render(data):
    push = notifier.render_pushplus_sections(deepcopy(data))
    return (notifier.render_email(deepcopy(data))[1], notifier.prepare_push_render(push).content,
            notifier.render_detail_html(deepcopy(data))), tuple(s.section_id for s in push.sections)


class OfferBindingContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", DUFFEL_TOKEN="offline",
                                     PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        for name in ("socket.create_connection", "socket.socket.connect", "smtplib.SMTP",
                     "smtplib.SMTP_SSL", "notifier.httpx.post", "sources.duffel_source.httpx.post"):
            self.enterContext(patch(name, side_effect=AssertionError("R94 offline: " + name)))
        for module, attr, path in (
            (config_loader, "RUNTIME_CONFIG_PATH", "absent.yaml"), (storage, "DB_PATH", "prices.db"),
            (api_usage, "DEFAULT_USAGE_PATH", "usage.json"), (plan_tracker, "DEFAULT_DATA_DIR", "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", "feedback.json"), (web_form, "SUBSCRIPTIONS_PATH", "subscriptions.json"),
        ):
            self.enterContext(patch.object(module, attr, root / path))
        for name in ("get_last_push_price", "get_last_push_snapshot", "track_plan_status"):
            self.enterContext(patch.object(notifier, name, return_value=None))
        self.enterContext(patch("sources.aggregator.safe_log"))

    def fixed_clock(self):
        for module in (analyzer, notifier):
            self.enterContext(patch.object(module, "datetime", Clock))
            self.enterContext(patch.object(module, "shanghai_today", return_value=Clock.now().date()))

    def test_g01_duffel_baggage_detail_distinguishes_unknown_missing_baggages_from_explicit_zero_and_supports_weight_only_allowance(self):
        invalid = [None, True, False, -1, "1", float("nan"), float("inf")]
        unknown = [None, [], [{}], [{"baggages": []}, {}]]
        for field in ("quantity", "weight"):
            for value in invalid:
                unknown.append([{"baggages": [{"type": "checked", field: value}]}])
        for passengers in unknown:
            row = offer(OUT, passengers)
            self.assertNotIn("checked", row["extra"]["baggage_detail"], passengers)
            flight = collector._normalize_detail_flight(row)
            for line in (notifier._pushplus_baggage_line_for_flight(flight),
                         notifier._compact_baggage_line(flight),
                         " ".join(notifier.format_baggage(flight["extra"]))):
                self.assertNotIn("不含免费托运", line, passengers)
        for value in invalid + [0]:
            self.assertIsNone(DuffelSource._weight_kg({"weight": value}))
        self.assertEqual(DuffelSource._weight_kg({"weight": 50, "weight_unit": "lb"}), 23)
        for bags in ([], [{"type": "carry_on", "quantity": 1}],
                     [{"type": "checked", "quantity": 0, "weight": 23}],
                     [{"type": "checked", "weight": 0}]):
            checked = offer(OUT, [{"baggages": bags}])["extra"]["baggage_detail"]["checked"]
            self.assertEqual(checked, dict(quantity=0, weight_kg=None, is_free=False))
        for kind in ("checked", "carry_on"):
            bag = dict(type=kind, quantity=None, weight=23, weight_unit="kg")
            detail = offer(OUT, [{"baggages": [bag]}])["extra"]["baggage_detail"]
            self.assertEqual(detail[kind], dict(quantity=0, weight_kg=23, is_free=True))

    def test_g02_unbound_cross_offer_baggage_never_claims_excluded_or_included_across_helpers(self):
        markers = [{"baggage_offer_matched": False}, {"applicable_to_current_quote": False},
                   {"quote_offer_id": "one", "baggage_offer_id": "other"}]
        markers.extend({"baggage_applicability": name} for name in CROSS)
        for marker in markers:
            for kind in ("free", "paid", "excluded", "unknown"):
                extra = dict(marker)
                row = dict(marker, extra=extra, has_baggage_info=True, flight_combo="MU501")
                if kind == "paid":
                    row["checked_baggage_eligibility"] = {"state": "paid_allowed_known_fee"}
                    row["price_estimate"] = {"extra_items": [{"name": "托运", "amount": 200}]}
                if kind in ("free", "excluded"):
                    free = kind == "free"
                    row["fare_rules"] = {"baggage": {"included": free, "note": "已含托运" if free else "仅含手提"}}
                    extra["baggage_detail"] = {"checked": dict(quantity=int(free), is_free=free)}
                    extra["checked_baggage_allowed"] = free
                for line in (notifier._pushplus_baggage_line_for_flight(row),
                             notifier._compact_baggage_line(row),
                             notifier._domestic_baggage_line({"main_flight": row}),
                             " ".join(notifier.format_baggage(extra)),
                             notifier._same_day_leg_baggage_text(row)):
                    self.assertIn("权益未确认", line, (marker, kind))
                    for term in ("不含免费托运", "不含托运", "仅含手提", "托运需另购", "已含", "免费1件"):
                        self.assertNotIn(term, line)
        card = notifier._same_day_alternative_card({"flight": row}, {})
        self.assertIn("权益未确认", card)

    def test_g03_unbound_cross_offer_refund_change_never_claims_free_paid_or_non_refundable_across_helpers(self):
        markers = [{"refund_change_offer_matched": False}, {"applicable_to_current_quote": False},
                   {"baggage_offer_matched": False}, {"quote_offer_id": "one", "refund_change_offer_id": "other"}]
        markers.extend({"refund_change_applicability": name} for name in (*CROSS, "inferred"))
        for marker in markers:
            for allowed, fee, label in ((True, 0, ""), (True, "免费", ""), (True, "¥300", ""),
                                        (False, None, ""), (True, 0, "免费退改")):
                extra = dict(marker, refundable=allowed, changeable=allowed,
                             refund_change=dict(changeable=allowed, refundable=allowed,
                                                change_fee=fee, refund_fee=fee))
                term = dict(allowed=allowed, fee=fee)
                row = dict(marker, price=800, total_duration_min=180, has_baggage_info=True,
                           extra=extra, fare_rules={"refund": dict(term, label=label), "change": term})
                plan = {"main_flight": row}
                pros, cons = notifier.generate_pros_cons(row, [row])
                self.assertEqual(notifier._verification_refund_line_for_flight(row), PENDING_RULE)
                for text in (notifier._compact_refund_line(row), notifier._plan_refund_line(plan),
                             notifier._domestic_refund_line(plan), " ".join(notifier._refund_change_lines(extra)),
                             " ".join(pros + cons)):
                    for word in ("免费退改", "免费改签", "免费退票", "可改签", "可退票", "可退可改", "不可改签", "不可退票"):
                        self.assertNotIn(word, text, marker)
                if label:
                    self.assertIn("资格待确认", notifier._plan_refund_line(plan))
                else:
                    self.assertEqual(notifier._plan_refund_line(plan), "")
        native = dict(baggage_offer_matched=False, refund_change_offer_matched=True, fare_rules={
            "change": {"allowed": True, "fee": 300}, "refund": {"allowed": True, "fee": 300}})
        self.assertIn("可改签(¥300) · 可退票(¥300)", notifier._compact_refund_line(native))
        native["extra"] = {"fare_verification": {"refund": {"applicable_to_current_quote": False}}}
        self.assertEqual(notifier._verification_refund_line_for_flight(native), PENDING_RULE)

    def assert_boundaries(self, row, price):
        self.assertEqual(row["price"], price)
        self.assertIs(row["baggage_offer_matched"], False)
        self.assertIs(row["refund_change_offer_matched"], False)
        flight = collector._normalize_detail_flight(row)
        for check in (analyzer.evaluate_checked_baggage_eligibility, analyzer.evaluate_refund_change_eligibility):
            self.assertEqual(check(flight)["state"], "pending_confirmation")

    def test_g04_juhe_800_plus_duffel_1300_unbound_oneway_three_surfaces_emit_zero_false_free_or_excluded_claims(self):
        self.fixed_clock()
        for reverse in (False, True):
            for bags, refundable in (([], True), ([{"type": "checked", "quantity": 1}], False)):
                rich = offer(OUT, [{"baggages": bags}], refundable)
                self.assertEqual(rich["price"], 1300)
                for row in collect(OUT, rich, reverse):
                    self.assert_boundaries(row, 800)
                    data = payload(analyze(row))
                    self.assertEqual(data["recommended_plans"][0]["price"], 800)
                    self.assertEqual(data["excluded_plans"][0]["price"], 600)
                    texts, ids = render(data)
                    self.assertEqual(ids, SECTIONS)
                    for text in texts:
                        self.assertIn(PENDING_BAG, text)
                        for claim in FALSE_CLAIMS + ("已含1件托运",):
                            self.assertNotIn(claim, text)
                    for text in (texts[0], texts[2]):
                        self.assertIn("MU999", text)
                        self.assertIn(PENDING_RULE, text)

    def test_g05_juhe_800_plus_duffel_1300_unbound_spliced_roundtrip_surfaces_emit_zero_false_free_or_excluded_claims(self):
        self.fixed_clock()
        legs = []
        for leg in (OUT, BACK):
            rich = offer(leg, [{"baggages": []}])
            self.assertEqual(rich["price"], leg[4] + 500)
            row, _ = collect(leg, rich)
            self.assert_boundaries(row, leg[4])
            legs.append(analyze(row))
        data = payload(*legs)
        plan = data["recommended_plans"][0]
        self.assertEqual((plan["purchase_mode"], plan["price"]), ("两个单程拼接", 1650))
        texts, ids = render(data)
        self.assertEqual(ids, SECTIONS)
        self.assertIn("行李/退改:行李:支付页需确认", texts[1])
        for text in (texts[0], texts[2]):
            self.assertEqual(text.count(PENDING_BAG), 2)
            self.assertEqual(text.count(PENDING_RULE), 2)
        for text in texts:
            for claim in FALSE_CLAIMS:
                self.assertNotIn(claim, text)

    def test_g06_four_bound_control_groups_free_paid_excluded_and_unknown_render_accurate_bound_claims(self):
        self.fixed_clock()
        free = "免费改签 · 免费退票"
        excluded = "不含免费托运(支付页核实)"
        cases = (
            ([{"type": "checked", "quantity": 1}], True, 0, "已含1件托运", free),
            ([], True, 300, "允许付费托运(未含在票价内)", "可改签(¥300) · 可退票(¥300)"),
            ([{"type": "checked", "quantity": None, "weight": 23, "weight_unit": "kg"}], True, 0, "已含托运23kg", free),
            ([], False, None, excluded, "不可改签 · 不可退票"),
            ([{"type": "carry_on", "quantity": 1}], False, None, excluded, "不可改签 · 不可退票"),
            (None, None, None, "支付页需确认", "请查询航司官网"),
            (None, True, None, "支付页需确认", "可改签(退改费用待确认) · 可退票(退改费用待确认)"),
        )
        for bags, allowed, fee, bag_text, rule_text in cases:
            legs = []
            for leg in (OUT, BACK):
                row = offer(leg, [{} if bags is None else {"baggages": bags}], allowed, fee)
                row.update(baggage_offer_matched=True, refund_change_offer_matched=True)
                if fee == 300:
                    row["checked_baggage_fee_spec"] = dict(
                        amount=100, currency="CNY", fee_unit="per_passenger", itinerary_scope="leg",
                        applicable_to_current_quote=True, included_in_fare=False)
                flight = collector._normalize_detail_flight(row)
                state = analyzer.evaluate_refund_change_eligibility(flight)["state"]
                self.assertEqual(state, {True: "eligible", False: "explicitly_ineligible",
                                         None: "pending_confirmation"}[allowed])
                if fee is not None:
                    self.assertEqual(analyzer.evaluate_checked_baggage_eligibility(flight)["state"],
                                     "paid_allowed_known_fee" if fee else "included_in_fare")
                legs.append(analyze(row))
            for count in (1, 2):
                data = payload(*legs[:count])
                texts, ids = render(data)
                self.assertEqual(ids, SECTIONS)
                if count == 2:
                    self.assertEqual(data["recommended_plans"][0]["purchase_mode"], "两个单程拼接")
                else:
                    self.assertIn("行李:" + bag_text, texts[1])
                for text in (texts[0], texts[2]):
                    self.assertGreaterEqual(text.count("行李:" + bag_text), count, bag_text)
                    self.assertGreaterEqual(text.count("退改:" + rule_text), count, rule_text)
                if bags is None:
                    for text in texts:
                        self.assertNotIn("免费", text)
        inferred = {"fare_rules": {"source": "国内标准规则推断",
                                   "baggage": {"included": True, "checked_kg": 20}}}
        for check in (analyzer.evaluate_checked_baggage_eligibility, analyzer.evaluate_refund_change_eligibility):
            self.assertEqual(check(inferred)["subreason"], "domestic_rule_inferred")
        self.assertIn("权益未确认", notifier._compact_baggage_line(inferred))

    def test_g07_untouched_protected_modules_eof_newlines_and_ast_locks_hold(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), len(INSPECT)), (35, 11, 2))
        for path, expected in PROTECTED.items():
            raw = (ROOT / path).read_bytes().replace(bytes([13, 10]), bytes([10]))
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, path)
        for path, count in ENDINGS.items():
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip(chr(10))), count, path)
        self.assertEqual({k: len(v) for k, v in SCOPES.items()}, {
            "notifier.py": 13, "analyzer.py": 36, "main.py": 6, "atomic_json_store.py": 1,
            "web_form.py": 12, "form_structure.py": 3,
        })
        for path, locks in SCOPES.items():
            source = (ROOT / path).read_text(encoding="utf-8-sig")
            functions = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)]
            for name, expected in locks.items():
                node, = [fn for fn in functions if fn.name == name]
                raw = ast.get_source_segment(source, node).encode("utf-8")
                self.assertEqual(hashlib.sha256(raw).hexdigest(), expected, name)
        for name, expected in INSPECT.items():
            raw = inspect.getsource(getattr(analyzer, name)).encode("utf-8")
            self.assertEqual(hashlib.sha256(raw).hexdigest(), expected)

    def test_g08_frozen_three_surfaces_form_baselines_and_pushplus_section_structure_stay_exact(self):
        fixture = json.loads((FIXTURES / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        texts, ids = render(fixture)
        self.assertEqual(ids, SECTIONS)
        locks = (
            (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        )
        for text, expected in zip(texts, locks):
            raw = text.encode("utf-8")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected)
        cases = json.loads((FIXTURES / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cases["scenarios"]), 11)
        for name, case in cases["scenarios"].items():
            for page in ("quick", "full"):
                data = fields(case["form_input"])
                data["form_page"] = page
                normalized = main.normalize_subscription(web_form.build_subscription(data))
                self.assertEqual(normalized, case["normalized_subscription"], (name, page))
                values = form_structure.subscription_to_form_values(normalized)
                self.assertEqual(main.normalize_subscription(web_form.build_subscription(fields(values))),
                                 normalized, (name, page))
