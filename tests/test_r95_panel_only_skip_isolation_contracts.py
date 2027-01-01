"""R95: a panel-only miss is not a reusable flight search."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date, datetime
import hashlib
import importlib
import inspect
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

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
import price_calendar
import request_cache as cache
from sources.aggregator import FlightAggregator
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
DAY = "2026-10-05"
NEXT = "2026-10-06"
DOMESTIC = ("PVG", "PEK")
DIRECT = ("PVG", "KIX")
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
 'test_same_day_business_mode.py': (77107,
                                    '066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd'),
 'tests/fixtures/form_normalization_baseline_v1.json': (180179,
                                                        '88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9'),
 'tests/fixtures/frozen_email/economy_payload.json': (168149,
                                                      '85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b'),
 'notifier.py': (682808, 'f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717'),
 'sources/duffel_source.py': (15317, '9a3504bbd74012a6c67cd1dfdba9a618177f5a0766c9f1813b1bfed08f8a6ac8'),
 'collection_plan.py': (40824, '8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e'),
 'price_calendar.py': (32579, 'ed826b625b120144faae40c360e883ab6ae09037025a87ed8551ca8124161c00'),
 'collection_ledger.py': (22000, 'd19d8851c8fbdcf0bbdc8716e6a59c34465fe69ab590f7864dc1149fa3625032'),
 'observations_store.py': (19506, '64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6'),
 'tests/test_calendar_timestamp_evidence.py': (16520,
                                               '99e8b9d97586f89f9a68bfbb5daaa460fbbd4f6e8be0e09de5b95fd090032dfb')}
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
 'request_cache.py': 1}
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
 'main.py': {'_deliver_notification': '99b6c2c75fe05845b4a2c9a9c4aa1d3f48ebceecd27baf4289f4a8a9716248bf',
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
                 'update_subscription_preference': 'b9040b59bcf840b4e8cf6be7ac9b4baf9ddac32d29d7698cd33d3d9a991e3f76'},
 'request_cache.py': {'_fresh': 'f2bff788ce50d64c78e29d77bc38989779881d81ccdc34652e767d78d6710655',
                      '_read_persistent_payload': '9d157743177cdb39ef0125cf82f7f5404083001b065c07abb7cfe3e001d78a15',
                      '_read_persistent': '9fc75ab4387f1dcb46d115b8183c9326a3989579b6f2579f9dc1f696f422c53b',
                      '_store_round_only_result': '76ccc870ae39f30a40df6eeeab85e85338d2d760b258b0154a7d59754085846c',
                      '_archive_listing_result': 'd01b94dd210bfaca1dfc43fe8cc86bea75a4b53306fd1e319891ed952e963350',
                      '_is_retryable_source_io_error': 'cea99f9bfba80fd19c2ede890822330eae9d480a021b1f234f864c8e498d01d3',
                      '_redact_error_text': '53269beb15a81b5e69c2dd2ef15fd1f2b0f14cb837bce7aa626ade00210044db',
                      '_redact_exception_path': '8479837b3e4596414629ea444c229e617334bad768ef9b9c78f4dd478de920d3'}}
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


def fields(values):
    result = MultiDict()
    for name, value in values.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                result.add(name, "true" if item is True else str(item))
    return result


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


def render(data):
    push = notifier.render_pushplus_sections(deepcopy(data))
    return (notifier.render_email(deepcopy(data))[1], notifier.prepare_push_render(push).content,
            notifier.render_detail_html(deepcopy(data))), tuple(s.section_id for s in push.sections)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 30, 16, tzinfo=tz)


class ListingSource:
    name = "juhe"
    route_type = "domestic"

    def __init__(self):
        self.calls = []
        self.mode = "success"

    def fetch(self, origin, dest, day, cabin_class):
        self.calls.append(day)
        if self.mode == "failed":
            raise ValueError("offline source failure")
        rows = [flight(origin, dest, "MU501", day, 1200)] if self.mode == "success" else []
        return {"source": self.name, "source_status": self.mode, "flights": rows, "raw": {}}


class PanelOnlyIsolationContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        for name in ("socket.create_connection", "socket.socket.connect", "smtplib.SMTP",
                     "smtplib.SMTP_SSL"):
            self.enterContext(patch(name, side_effect=AssertionError("R95 offline: " + name)))
        modules = (sys.modules.get("httpx"), getattr(notifier, "httpx", None), getattr(main, "httpx", None))
        for mod in {id(m): m for m in modules if m is not None}.values():
            for attr in ("get", "post", "put", "delete", "request"):
                self.enterContext(patch.object(
                    mod, attr, create=True, side_effect=AssertionError("R95 offline: httpx." + attr)))
            for cls_name in ("Client", "AsyncClient"):
                cls = getattr(mod, cls_name, None)
                if cls is not None and hasattr(cls, "send"):
                    self.enterContext(patch.object(
                        cls, "send", side_effect=AssertionError(f"R95 offline: httpx.{cls_name}.send")))
        for module, key, path in (
            (config_loader, "RUNTIME_CONFIG_PATH", "absent.yaml"), (storage, "DB_PATH", "prices.db"),
            (api_usage, "DEFAULT_USAGE_PATH", "usage.json"), (plan_tracker, "DEFAULT_DATA_DIR", "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", "feedback.json"), (web_form, "SUBSCRIPTIONS_PATH", "subscriptions.json"),
        ):
            self.enterContext(patch.object(module, key, self.root / path))
        for name in ("request_cache.safe_log", "collection_plan.safe_log", "sources.aggregator.safe_log",
                     "request_cache.append_round_evidence"):
            self.enterContext(patch(name))
        self.enterContext(patch.object(cache, "datetime", Clock))
        self.enterContext(patch.object(collection_plan, "shanghai_today", return_value=date(2026, 9, 30)))
        self.enterContext(patch.object(price_calendar, "shanghai_today", return_value=date(2026, 9, 30)))
        self.enterContext(patch.object(price_calendar, "load_calendar", return_value={"dates": {}}))
        self.source = ListingSource()
        self.cache_dir = self.root / "cache"
        self.db = self.root / "observations.sqlite3"
        cache.reset_for_tests(self.cache_dir)
        self.addCleanup(cache.reset_for_tests, None)
        obs.init_observations_db(self.db)

    def start(self, name):
        cache.start_request_cache_round(name)
        obs.set_current_round(name, self.db)

    def execute(self, day, calendars):
        sub = dict(origin=DOMESTIC[0], destination=DOMESTIC[1], depart_date=day, route_type="domestic")
        plan = collection_plan.build_collection_plan(
            subscriptions=[sub], source_builder=lambda *a, **kw: ([self.source], []),
            include_calendars=calendars, fresh_scope="primary_only",
        )
        primary = plan._requests[cache.cache_key(self.source, *DOMESTIC, day)]
        self.assertIn("主行程", primary.reasons)
        self.assertFalse(primary.panel_only)
        self.assertFalse(primary.force_fresh)
        if calendars:
            panel = plan._requests[cache.cache_key(self.source, *DOMESTIC, NEXT)]
            self.assertIn("低价日历", panel.reasons)
            self.assertTrue(panel.panel_only)
        cache.activate_collection_plan(plan.request_keys, panel_only_keys=plan.panel_only_keys)
        try:
            report = plan.execute()
        finally:
            cache.deactivate_collection_plan()
        self.assertIs(report.ledger_degraded, False)
        self.assertEqual(report.actual_requests - report.retries + report.cache_hits + report.panel_reused
                         + report.source_skips + report.conditional_skipped, plan.unique_count)
        return report

    def fetch(self, day=NEXT, panel_only=False, **kwargs):
        return cache.cached_fetch(self.source, *DIRECT, day, panel_only=panel_only,
                                  include_cache_details=True, **kwargs)

    def assert_quote(self, result):
        self.assertIsInstance(result, dict)
        self.assertEqual([(f["flight_combo"], f["price"]) for f in result["flights"]], [("MU501", 1200)])

    def test_g01_cross_round_d_plus_1_promoted_from_panel_only_calendar_to_primary_executes_live_fetch(self):
        first = cache.cache_key(self.source, *DOMESTIC, DAY)
        second = cache.cache_key(self.source, *DOMESTIC, NEXT)
        self.start("r95-g01-round1")
        report = self.execute(DAY, True)
        self.assertEqual(self.source.calls, [DAY])
        missing, = [o.result for o in report.outcomes if o.request_key == second]
        self.assertEqual((missing["source_status"], missing["collection_state"]),
                         ("skipped_panel_only", "panel_missing"))
        self.assertTrue(cache._cache_path(first).is_file())
        self.assertFalse(cache._cache_path(second).exists())
        self.assertEqual(obs.count_observations_for_round("r95-g01-round1", db_path=self.db), 1)
        self.start("r95-g01-round2")
        self.assertNotIn(second, cache._request_cache)
        self.assertNotIn(second, cache._round_only_result_keys)
        self.assertIn(first, cache._request_cache)
        report = self.execute(NEXT, False)
        self.assertEqual((report.actual_requests, report.cache_hits), (1, 0))
        outcome, = report.outcomes
        self.assertEqual((outcome.execution_status, outcome.cache_status, outcome.reuse_kind),
                         ("success", "fresh", None))
        result = FlightAggregator([self.source], []).collect_from_outcomes(*DOMESTIC, NEXT, report.outcomes)
        self.assert_quote(result)
        self.assertEqual(self.source.calls, [DAY, NEXT])
        self.assertTrue(cache._cache_path(second).is_file())

    def test_g02_unrounded_direct_cached_fetch_and_aggregator_never_treat_skipped_panel_only_as_persistent_cache(self):
        self.assertIsNone(cache._current_stats_round_id)
        key = cache.cache_key(self.source, *DIRECT, NEXT)
        missing, status, reuse = self.fetch(panel_only=True)
        self.assertEqual((missing["source_status"], status, reuse), ("skipped_panel_only", "skipped", None))
        self.assertEqual(self.source.calls, [])
        self.assertEqual(cache._request_cache[key]["fetched_at"], Clock.now().isoformat(timespec="seconds"))
        self.assertFalse(list(self.cache_dir.glob("api_*.json")))
        result, status, reuse = self.fetch(force_fresh=False)
        self.assertEqual((status, reuse), ("fresh", None))
        self.assert_quote(result)
        self.assertEqual(cache.get_request_cache_stats()["hits"], 0)
        self.assertEqual(self.source.calls, [NEXT])
        self.assertTrue(cache._cache_path(key).is_file())
        agg = FlightAggregator([self.source], [])
        agg.collect(*DIRECT, "2026-10-07", panel_only=True)
        self.assertEqual(self.source.calls, [NEXT])
        result = agg.collect(*DIRECT, "2026-10-07")
        self.assert_quote(result)
        self.assertEqual(result["request_cache_status"], "fresh")
        self.assertEqual(self.source.calls, [NEXT, "2026-10-07"])

    def test_g03_same_round_panel_only_idempotence_and_upgrade_to_live_fetch_with_clean_round_pinning(self):
        self.start("r95-g03-round1")
        key = cache.cache_key(self.source, *DIRECT, NEXT)
        with patch.object(cache, "panel_reuse_result", wraps=cache.panel_reuse_result) as panel:
            self.assertEqual(self.fetch(panel_only=True)[1:], ("skipped", None))
            self.assertEqual(self.fetch(panel_only=True)[1:], ("skipped", "in_round_cache"))
            self.assertEqual(panel.call_count, 1)
            self.assertEqual(self.source.calls, [])
        fresh, status, reuse = self.fetch(force_fresh=False)
        self.assertEqual((status, reuse), ("fresh", None))
        self.assert_quote(fresh)
        self.assertNotIn(key, cache._round_only_result_keys)
        self.assertIn(key, cache._resolved_request_keys_this_round)
        for kwargs in ({"panel_only": True}, {"force_fresh": True}):
            row, status, reuse = self.fetch(**kwargs)
            self.assertEqual((status, reuse), ("cache", "in_round_cache"))
            self.assertEqual(row, fresh)
        self.assertEqual(self.source.calls, [NEXT])
        self.start("r95-g03-round2")
        self.assertEqual(cache._request_cache[key]["result"], fresh)

    def test_g04_valid_disk_persistent_cache_survives_prior_panel_only_skip_while_forged_skipped_disk_payload_is_rejected(self):
        key = cache.cache_key(self.source, *DIRECT, NEXT)
        path = cache._cache_path(key)
        self.assertEqual(self.fetch()[1:], ("fresh", None))
        original = path.read_bytes()
        disk = json.loads(original)
        self.source.calls.clear()
        with patch.object(cache, "panel_reuse_result", return_value=None):
            for across in (False, True):
                cache.reset_request_cache()
                self.start("r95-disk-skip")
                self.assertEqual(self.fetch(panel_only=True)[1:], ("skipped", None))
                self.assertEqual(path.read_bytes(), original)
                if across:
                    self.start("r95-disk-upgrade")
                row, status, reuse = self.fetch(force_fresh=False)
                self.assertEqual((status, reuse), ("cache", "persistent_cache"))
                self.assert_quote(row)
                self.assertEqual(self.source.calls, [])
                self.assertEqual(cache._request_cache[key]["fetched_at"], disk["fetched_at"])
                self.assertNotIn(key, cache._round_only_result_keys)
                self.assertEqual(path.read_bytes(), original)
            cache.reset_request_cache()
            disk["result"].update(source_status="skipped_panel_only", flights=[])
            path.write_text(json.dumps(disk), encoding="utf-8")
            row, status, reuse = self.fetch()
            self.assertEqual((status, reuse), ("fresh", None))
            self.assert_quote(row)
            self.assertEqual(self.source.calls, [NEXT])

    def test_g05_implicit_plan_panel_only_and_non_persistent_memory_entries_never_masquerade_as_persistent_cache_while_in_round_pins_hold(self):
        key = cache.cache_key(self.source, *DIRECT, NEXT)
        self.start("r95-g05-round1")
        cache.activate_collection_plan({key}, panel_only_keys={key})
        try:
            row, status, reuse = self.fetch(panel_only=None, request_reason="低价日历")
            self.assertEqual((row["source_status"], status, reuse), ("skipped_panel_only", "skipped", None))
        finally:
            cache.deactivate_collection_plan()
        self.start("r95-g05-round2")
        self.assertEqual(self.fetch(panel_only=None, force_fresh=False)[1:], ("fresh", None))
        self.assertEqual(self.source.calls, [NEXT])

        cache.reset_request_cache()
        self.assertIsNone(cache._current_stats_round_id)
        cache.record_planned_source_skip(self.source, *DIRECT, DAY, reason="配额保护")
        self.assertEqual(self.fetch(DAY, force_fresh=False)[1:], ("fresh", None))
        self.assertEqual(self.source.calls, [NEXT, DAY])
        self.assertNotIn(cache.cache_key(self.source, *DIRECT, DAY), cache._round_only_result_keys)

        self.source.calls.clear()
        self.start("r95-g05-active")
        cases = (("2026-10-07", "empty", "round_empty"),
                 ("2026-10-08", "failed", "round_failed"),
                 ("2026-10-09", "quota", "skipped"))
        for day, mode, pin in cases:
            if mode == "quota":
                first = cache.record_planned_source_skip(self.source, *DIRECT, day, reason="配额保护")
                self.assertEqual(first["source_status"], "skipped_quota_protection")
            else:
                self.source.mode = mode
                first = self.fetch(day)[0]
                self.assertEqual(first["source_status"], mode)
            self.assertEqual(self.fetch(day), (first, pin, "in_round_cache"))
        self.assertEqual(self.source.calls, ["2026-10-07", "2026-10-08"])
        self.start("r95-g05-retry")
        self.source.calls.clear()
        self.source.mode = "success"
        for day, _, _ in cases:
            self.assertNotIn(cache.cache_key(self.source, *DIRECT, day), cache._request_cache)
            self.assertEqual(self.fetch(day)[1:], ("fresh", None))
        self.assertEqual(self.source.calls, [day for day, _, _ in cases])

    def test_g06_collection_ledger_cells_and_plan_report_record_round2_d_plus_1_as_live_success_not_persistent_cache_reuse(self):
        self.start("r95-g06-first")
        first = self.execute(DAY, True)
        self.start("r95-g06-second")
        second = self.execute(NEXT, False)
        with obs.managed_observation_connection(self.db) as db:
            cells = db.execute(
                "SELECT round_id, execution_status, skip_reason_code, reuse_kind, cache_status, "
                "valid_result_count, written_count FROM collection_cells WHERE depart_date=? ORDER BY round_id",
                (NEXT,),
            ).fetchall()
            self.assertEqual(cells, [
                ("r95-g06-first", "skipped", "panel_only", None, "skipped", 0, 0),
                ("r95-g06-second", "success", None, None, "fresh", 1, 1),
            ])
            self.assertEqual(db.execute(
                "SELECT round_id, price_cny FROM observations WHERE depart_date=?", (NEXT,)
            ).fetchall(), [("r95-g06-second", 1200)])
        self.assertEqual((first.actual_requests, second.actual_requests, second.cache_hits), (1, 1, 0))
        self.assertEqual(self.source.calls, [DAY, NEXT])

    def test_g07_untouched_protected_modules_eof_newlines_and_scoped_ast_locks_hold(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), len(INSPECT)), (42, 12, 2))
        for path, expected in PROTECTED.items():
            raw = (ROOT / path).read_bytes().replace(bytes([13, 10]), bytes([10]))
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, path)
        for path, count in ENDINGS.items():
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip(chr(10))), count, path)
        self.assertEqual({k: len(v) for k, v in SCOPES.items()}, {
            "notifier.py": 13, "analyzer.py": 36, "main.py": 6, "atomic_json_store.py": 1,
            "web_form.py": 12, "form_structure.py": 3, "request_cache.py": 8,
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

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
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
        self.assertEqual(hashlib.sha256(raw).hexdigest(), "c7026374d8360b07faa053b401d8c91d28d0403bdc940f71827255863bab6210")
