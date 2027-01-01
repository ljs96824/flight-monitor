"""R98: reused quotes retain their observation TTL; only eligible prices compete."""

import ast
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import smtplib
import socket
import tempfile
import unittest
from unittest.mock import patch

import httpx
from werkzeug.datastructures import MultiDict

import analyzer
import api_usage
import collection_plan as plans
import config_loader
import form_structure
import main
import notifier
import observations_store as observations
import plan_tracker
import price_calendar as calendar
from project_time import SHANGHAI_TZ
import request_cache as cache
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
TRIP = ("PVG", "PEK", "2026-10-06")
ORIGIN, DEST, DAY = TRIP
NEXT = "2026-10-07"
T0 = datetime(2026, 9, 30, 10, tzinfo=SHANGHAI_TZ)
REFRESH = T0 + timedelta(hours=5)
EXPIRES = T0 + timedelta(hours=6)
CHEAPER = "前后日期更便宜"

PROTECTED = {'sources/fare_rules.py': (3669, 'c7b0da8c0054b01019af3088fb8630949edccbc2490955fdb65dece6738af916'),
 'sources/juhe_source.py': (21312, '1969a55d15947c31edac73134735e18727bdb3a89b06f8aa9797beaa5b6eff3d'),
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
 'tests/fixtures/frozen_email/economy_payload.json': (168149,
                                                      '85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b'),
 'notifier.py': (682808, 'f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717'),
 'sources/duffel_source.py': (15317, '9a3504bbd74012a6c67cd1dfdba9a618177f5a0766c9f1813b1bfed08f8a6ac8'),
 'collection_ledger.py': (22000, 'd19d8851c8fbdcf0bbdc8716e6a59c34465fe69ab590f7864dc1149fa3625032'),
 'observations_store.py': (19506, '64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6'),
 'tests/test_calendar_timestamp_evidence.py': (16520,
                                               '99e8b9d97586f89f9a68bfbb5daaa460fbbd4f6e8be0e09de5b95fd090032dfb'),
 'request_cache.py': (54364, 'ccb99f217dc5add8bb0f76623fb814e555b855049801d5ae8283bac9b845366f'),
 'tests/test_calendar_lowest_scope.py': (11801, 'cf7807e05bb78f96f52c9e105ba2106a03e164109b747870d982081ca3dfc2c3'),
 'tests/test_calendar_price_finiteness.py': (12383, 'ebc174165b56f6f98999ba9eb3757e5491e1e19f8b3e732050bd54652cc57b68'),
 'test_price_calendar_freshness.py': (13674, 'bc0d7d824bdc11c5db0b865f3f308a9720ea33c2f37091545243906566d95411'),
 'test_source_factory_reachability.py': (38450, '099274ff406fd129037a9e3e4b343b76326e56db7eb323b69c5b156a0f1e2c23'),
 'collection_plan.py': (40824, '8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e'),
 'sources/aggregator.py': (68214, '3ee9fa95fecd10ffb00f40d5ad36c5231245e6a5d5b944b82327fd1778cfa6ad'),
 'observation_time.py': (2426, 'f2e291affa48fd31cd9bec50a1b696ea28e617f301dfa32cda4e998ec31ae24b'),
 'test_price_calendar.py': (14327, 'ca4771c1684c026751b9edb97579b919b6bd36e6da2830c8243793743a735fe6'),
 'test_price_calendar_payload.py': (16628, '9c42287737b6d1c70cb9e98f3ac5c22e132c201f2bfe16ef9a5b51e6682ffba5'),
 'test_determine_push_type_characterization.py': (14755,
                                                  '8377cb7d36ec2bf04de602da99e3512a992091f57c8c83bfb5bfb61b1b8796f7'),
 'tests/test_persistent_cache_age_preservation.py': (14058,
                                                     '464dcc03c552104e74b94ae83aca2644b9ed6f61923939d9b6b64ad88362b40f'),
 'tests/test_cache_freshness_bounds.py': (9928, '66d79174f431679e9493c2a5a543e4191f1c2a12baa7422bcff7fb96f71170a4'),
 'tests/test_future_timestamp_freshness.py': (8510, 'bb52fc687fe4edee20682a392020ff89bac517faf311661636d4a900f711e3ec')}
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
 'price_calendar.py': 1,
 'collection_plan.py': 1,
 'sources/aggregator.py': 1}
AST_DUMP_SCOPES = {'collection_plan.py': {'_build_request_outcome': 'd577a06d39e723f9794446ce22e1426ee6a81041da0b6249e73d45f3108dd736',
                        '_calendar_dates': 'f8f0a3dd8256c13dc2191badee65c295ad7b0b7840622a13142f6fd0bece8246',
                        'build_collection_plan': 'bbc477ec937db5c1365f801994b0818281278e09a6350d23d113990e7ef08e2c'},
 'sources/aggregator.py': {'_merge_flight_fields': '2326655d5bdace5d7f653eb02c86e7a94085b2d946ce20c43df8a5c59a0c4d34',
                           'build_default_sources': '59537046bef906e230d8d867d647008b7b9141a5b3170e417b0ecd9f86998740'},
 'request_cache.py': {'record_planned_source_skip': 'd466de20ee2623975a0c9b5d87ecfa10694a92c4d13b2534ed6d738b9a831def',
                      'cached_fetch': 'c4c2affe1de70a7e0d166df8336522db10be99055d7dc6a5d5f9c4b39ab2a38a'},
 'price_calendar.py': {'calendar_record_is_eligible': '5e051ea2974d6bad27f57e7486202e20f784fe91fee5d3893a17fa7c7fab2127',
                       '_query_dates': '822fc725cf8ca34e8a4b5962c0d4f920092fd1da0e579d545479f425e8c68bac',
                       '_valid_price': 'a7823b9900997190ce226b370f6cebf49ee3594f8af9a0ccdf5a25539996733e',
                       'analyze_date_savings': '4ce07fe93efd73f8aa29ea617c9622d7e6035a5936115aee6dfc4c276ee667ba',
                       'analyze_weekday_pattern': '5a6ba5c0c6b520b110b93eaa5168a6c77e24bc256fe5914dfbeaace61ea1fc03',
                       'calendar_rows': '75abb9b55f5b9e0307cb6d2c25b59a62c7f981198b1062b773f4e08bfec62449',
                       'calendar_price_on_date': '08f126d2098a587cfbbca5f182823a195ecec5e9e6b391e07c1b919ade3b54eb',
                       'roundtrip_calendar_rows': '64fd69e00b67d94944158de518076f48c373888d72a84520b66924604432d7c6',
                       'analyze_row_savings': '0c6d6351ac5f6f06729b113f439e004add0ef82c0cbde5031a4a94308362df60',
                       '_normalized_calendar_record': '1b1fcf3bfe439a429e1b32a867842fcb1e8701559fc6c1014bd139a9beb321c7',
                       '_status_text': 'b43fceedd6ba82887378130fdb18e19ec572429855d22e76ab8150dceaa98708'},
 'analyzer.py': {'determine_push_type': '7d26a046e76189a6bcc2a4fd709b62d33c4c6f278b302506a9638158859c53d5',
                 'analyze_price_calendar': 'f5b4b82edb795419769fcb496cf77f02cac185ec915d4dec563ad8b606284dce',
                 'analyze_roundtrip_price_calendar': '2e0b3d033d70afc68869d43d6ab505f5678054ecc23bdd0ab389ca61b054ba9e',
                 'build_price_hint_from_calendar': 'f8c9b5d81bb5ea17e6ddc7cd50f72240e0c63fa89579d0f1f808fd684acf36c3',
                 '_calendar_selected_price': 'a9afc85fb6759084c7542f78f32b0650905ea5cdc60370c440b21917d9e65fa0'}}
SOURCE_SEGMENT_SCOPES = {'_assert_dated_datetime': '2894d2ad899d49e7734fd9e94c0507b2996c8f7f8a7d323c8d85fe35b0d1600e',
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
 'verify_fare_rules': 'c0120524c3e675e88c602b3e18c62d3f8989c20faed0e4048d9c5a26b75a885d'}
INSPECT = {'match_time_preference': '2e21c6f1cb34a5300b194c59b167b52753e321f2d7e696685c153f64c98af93f',
 'parse_flight_time': '9a55d7e7d427adf2469b269546262ebc3d3264ec7f7cae4b7df537f1a4177297'}


def fixture(name):
    return json.loads((ROOT / "tests/fixtures" / name).read_text(encoding="utf-8"))


def form_fields(values):
    fields = MultiDict()
    for key, value in values.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None and item is not False:
                fields.add(key, "true" if item is True else str(item))
    return fields


class Clock(datetime):
    instant = REFRESH
    local = SHANGHAI_TZ

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls.instant.astimezone(cls.local).replace(tzinfo=None)
        return cls.instant.astimezone(tz)


def quote(stamp, day=NEXT, price=480, status="success"):
    flight = dict(
        flight_combo="MU501", airline="MU", price=price, currency="CNY",
        source="juhe", data_source="juhe", cabin_class="economy", stops=0, total_duration_min=150,
        departure_airport=ORIGIN, arrival_airport=DEST, departure_date=day,
        departure_time="13:00", arrival_time="15:30", layovers=[], collected_at=stamp,
        segments=[dict(flight_no="MU501", airline="MU", dep_airport=ORIGIN, arr_airport=DEST,
                       dep_time=day + " 13:00", arr_time=day + " 15:30", duration_min=150)],
    )
    return dict(source="juhe", source_status=status, flights=[flight], raw={}, collected_at=stamp)


class LocalSource:
    name = "juhe"
    route_type = "domestic"

    def __init__(self, internal=False):
        self.internal = internal
        self.calls = []

    def fetch(self, origin, dest, day, cabin):
        self.calls.append((origin, dest, day, cabin))
        if self.internal:
            return quote(T0.isoformat(), day, status="cache")
        return quote(Clock.instant.isoformat(), day)


class CalendarObservationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        targets = [(socket.socket, "connect"), (socket, "create_connection"),
                   (smtplib, "SMTP"), (smtplib, "SMTP_SSL")]
        modules = (httpx, getattr(main, "httpx", None), getattr(notifier, "httpx", None))
        for module in {id(m): m for m in modules if m is not None}.values():
            targets.extend((module, name) for name in
                           ("request", "get", "post", "put", "delete", "patch", "head", "options", "stream"))
            for name in ("Client", "AsyncClient"):
                client = getattr(module, name, None)
                if client is not None and hasattr(client, "send"):
                    targets.append((client, "send"))
        for owner, name in targets:
            blocked = self.enterContext(patch.object(owner, name, create=True, side_effect=AssertionError("offline")))
            self.addCleanup(blocked.assert_not_called)
        for module, key, path in (
            (calendar, "DEFAULT_DATA_DIR", "calendar"), (storage, "DB_PATH", "prices.db"),
            (config_loader, "RUNTIME_CONFIG_PATH", "absent.yaml"), (api_usage, "DEFAULT_USAGE_PATH", "usage.json"),
            (plan_tracker, "DEFAULT_DATA_DIR", "plans"), (plan_tracker, "DEFAULT_FEEDBACK_PATH", "feedback.json"),
            (web_form, "SUBSCRIPTIONS_PATH", "subscriptions.json"),
        ):
            self.enterContext(patch.object(module, key, self.root / path))
        for module in (calendar, plans, notifier):
            self.enterContext(patch.object(module, "shanghai_today", return_value=T0.date()))
        self.enterContext(patch.object(calendar, "_shanghai_now", side_effect=lambda: Clock.instant))
        self.enterContext(patch.object(cache, "append_round_evidence"))
        self.enterContext(patch.object(Clock, "instant", REFRESH))
        self.enterContext(patch.object(Clock, "local", SHANGHAI_TZ))
        cache.reset_for_tests(self.root / "cache")
        self.addCleanup(cache.reset_for_tests, None)

    def scenario(self, name, *, internal=False):
        self.route = "PVG-PEK-" + name
        self.source = LocalSource(internal)
        self.key = cache.cache_key(self.source, ORIGIN, DEST, NEXT)
        self.db = self.root / name / "observations.sqlite3"
        cache.reset_for_tests(self.db.parent / "cache")
        Clock.instant = REFRESH

    def run_plan(self):
        plan = plans.CollectionPlan()
        plan.add_request(self.source, ORIGIN, DEST, NEXT, reason="低价日历", ttl_seconds=21600)
        return plan.execute()

    def seed(self, stamp, fetched):
        cache._write_persistent(self.key, quote(stamp), source=self.source, fetched_at=fetched)
        self.assertTrue(cache._cache_path(self.key).is_file())

    def seed_panel(self, observed):
        self.seed(observed.isoformat(), observed.replace(tzinfo=None).isoformat())
        receipt = observations.append_observations(
            quote(observed.isoformat())["flights"], round_id="panel", route_type="domestic",
            origin_airport=ORIGIN, dest_airport=DEST, depart_date=NEXT, cabin_class="economy",
            source="juhe", observed_at=observed.isoformat(), db_path=self.db,
        )
        self.assertEqual(receipt["written"], 1)

    def refresh(self, observed, *, hours=6, hit=None, today=REFRESH):
        details = []

        def traced_fetch(*args, **kwargs):
            result = cache.cached_fetch(*args, **kwargs)
            if isinstance(result, tuple):
                details.append(result[1:])
            return result

        with patch.object(calendar, "_query_dates", return_value=[date.fromisoformat(NEXT)]), \
                patch.object(calendar, "cached_fetch", traced_fetch):
            value = calendar.update_calendar(self.route, *TRIP, self.source, cache_hours=hours, sleep_seconds=0)
        deadline = observed + timedelta(hours=hours)
        status = "stale" if deadline <= today else "success"
        disk = calendar.load_calendar(self.route)
        raw = json.loads(calendar.calendar_path(self.route).read_text(encoding="utf-8"))
        for snapshot in (value, raw, disk):
            row = snapshot["dates"][NEXT]
            self.assertEqual(row["status"], status, self.route)
            self.assertEqual(row["last_attempt_at"], today.isoformat())
            self.assertEqual(row["last_success_at"], observed.isoformat())
            self.assertEqual(row["updated_at"], observed.isoformat())
            self.assertEqual(row["stale_after"], deadline.isoformat())
            self.assertIs(calendar.calendar_record_is_eligible(row, now=today), status == "success")
        if hit:
            self.assertEqual(details, [hit])

    def assert_push(self, analysis, current=900, expected=False):
        self.assertIs(analyzer._has_cheaper_nearby_date(analysis, current), expected)
        pushed = analyzer.determine_push_type(current, days_to_dept=30, analysis_result=analysis)
        self.assertIs(pushed["type"] == CHEAPER, expected)

    def test_g01_reused_persistent_cache_anchors_calendar_expiry_to_observation_time_never_eleven_hours(self):
        with patch.object(cache, "datetime", Clock):
            for mode in ("memory", "disk", "plan"):
                self.scenario(mode)
                Clock.instant = T0
                cache.cached_fetch(self.source, ORIGIN, DEST, NEXT)
                self.assertEqual(len(self.source.calls), 1)
                if mode != "memory":
                    cache._request_cache.clear()
                Clock.instant = REFRESH
                cache.start_request_cache_round("reuse")
                if mode == "plan":
                    report = self.run_plan()
                    self.assertEqual((report.cache_hits, report.actual_requests), (1, 0))
                    self.assertNotIn(self.key, cache._actual_request_keys_this_round)
                self.refresh(T0, hit=("cache", "in_round_cache" if mode == "plan" else "persistent_cache"))
                self.assertEqual(len(self.source.calls), 1)
                Clock.instant = EXPIRES - timedelta(minutes=1)
                fresh = calendar.load_calendar(self.route)["dates"][NEXT]
                self.assertEqual(fresh["status"], "success")
                self.assertTrue(calendar.calendar_record_is_eligible(fresh))
                for Clock.instant in (EXPIRES, T0 + timedelta(hours=10)):
                    data = calendar.load_calendar(self.route)
                    self.assertEqual(data["dates"][NEXT]["status"], "stale")
                    data["dates"][DAY] = dict(min_price=900, updated_at=Clock.instant.isoformat())
                    rows = calendar.calendar_rows(data, DAY)
                    self.assertEqual(len(rows), 2)
                    self.assertTrue(rows[0]["selected"] and rows[0]["eligible_for_recommendation"])
                    late = rows[1]
                    self.assertEqual((late["status"], late["status_text"]), ("stale", "历史参考(已过期)"))
                    self.assertEqual((late["eligible_for_recommendation"], late["historical_reference"],
                                      late["lowest"]), (False, True, False))
                    self.assertEqual(calendar.analyze_date_savings(data, DAY, current_price=900), [])
                    self.assert_push({"price_calendar": {"rows": rows}})

    def test_g02_panel_reuse_and_internal_source_cache_preserve_underlying_observation_deadline_while_live_fetch_gets_full_ttl(self):
        with patch.object(cache, "datetime", Clock), patch.object(observations, "datetime", Clock):
            for planned in (False, True):
                self.scenario("panel-" + str(planned))
                self.seed_panel(T0)
                cache.start_request_cache_round("panel-reuse")
                if planned:
                    self.assertEqual(self.run_plan().panel_reused, 1)
                self.refresh(T0, hit=("cache", "in_round_cache") if planned else ("panel", "panel"))
                self.assertEqual(self.source.calls, [])
                self.assertEqual(cache._request_cache[self.key]["cache_status"], "panel")

            self.scenario("internal", internal=True)
            self.refresh(T0, hit=("cache", "internal_source_cache"))
            self.assertEqual(len(self.source.calls), 1)

            for planned in (False, True):
                self.scenario("live-" + str(planned))
                cache.start_request_cache_round("live")
                if planned:
                    self.assertEqual(self.run_plan().actual_requests, 1)
                    self.assertIn(self.key, cache._actual_request_keys_this_round)
                self.refresh(REFRESH, hit=("cache", "in_round_cache") if planned else ("fresh", None))
                self.assertEqual(len(self.source.calls), 1)
                self.assertEqual(cache._request_cache[self.key]["cache_status"], "fresh")

    def test_g03_utc_runner_naive_wall_clock_and_aware_offset_timestamps_anchor_identically_in_shanghai_tz(self):
        with patch.object(cache, "datetime", Clock):
            for i, (local, stamp) in enumerate((
                (SHANGHAI_TZ, "2026-09-30T10:00:00+08:00"),
                (SHANGHAI_TZ, "2026-09-30T02:00:00Z"),
                (SHANGHAI_TZ, "2026-09-29T21:00:00-05:00"),
                (SHANGHAI_TZ, None),
                (timezone.utc, None),
            )):
                self.scenario("zone-" + str(i))
                Clock.local = local
                Clock.instant = T0
                original = stamp or Clock.now().isoformat()
                if local == timezone.utc:
                    self.assertEqual(original, "2026-09-30T02:00:00")
                Clock.instant += timedelta(minutes=5)
                self.seed(original, Clock.now().isoformat())
                Clock.instant = REFRESH
                if local == timezone.utc:
                    self.assertEqual(Clock.now().isoformat(), "2026-09-30T07:00:00")
                self.refresh(T0, hit=("cache", "persistent_cache"))
                self.assertEqual(self.source.calls, [])

    def test_g04_mixed_oneway_calendar_rows_never_trigger_cheaper_nearby_push_type_from_ineligible_rows(self):
        selected = dict(min_price=900, status="success", last_success_at=REFRESH.isoformat())
        for flags in (
            dict(status="success", updated_at=(REFRESH - timedelta(hours=10)).isoformat()),
            dict(status="skipped", source_status="skipped_panel_only"),
            dict(status="failed", error_type="PermissionError"),
            dict(status="empty"),
            dict(status="success", stale_after="malformed"),
            dict(status="success", last_success_at=(REFRESH + timedelta(hours=1)).isoformat()),
        ):
            data = {"dates": {DAY: selected, NEXT: dict(min_price=480, **flags)}}
            rows = calendar.calendar_rows(data, DAY)
            self.assertTrue(rows[0]["eligible_for_recommendation"])
            self.assertFalse(rows[1]["eligible_for_recommendation"])
            self.assertTrue(rows[1]["historical_reference"])
            if "stale_after" in flags:
                self.assertEqual(rows[1]["error_type"], "CalendarInvalidDeadline")
            if "last_success_at" in flags:
                self.assertEqual(rows[1]["error_type"], "CalendarFutureSuccess")
            self.assertEqual(calendar.analyze_date_savings(data, DAY, 900), [])
            self.assert_push({"price_calendar": {"rows": rows}})

        for flags in ({}, dict(status="success", eligible_for_recommendation=True)):
            rows = [dict(date=DAY, selected=True, min_price=900, **flags),
                    dict(date=NEXT, selected=False, min_price=500, **flags)]
            self.assert_push({"price_calendar": {"rows": rows}}, expected=True)

    def test_g05_roundtrip_calendar_ineligible_selected_row_and_fallback_nearby_dates_align_across_notifier_payload(self):
        for status in ("stale", "skipped", "failed"):
            data = {"dates": {DAY: dict(min_price=900, updated_at=REFRESH.isoformat()),
                              NEXT: dict(min_price=480, status=status)}}
            rows = calendar.roundtrip_calendar_rows(data, DAY, return_low=450, return_date="2026-10-10")
            self.assertEqual([r["min_price"] for r in rows], [1350, 930])
            self.assertEqual(calendar.analyze_row_savings(rows, DAY), [])
            self.assert_push(dict(round_trip=True, price_calendar=dict(rows=rows)), 1350)
        low = dict(date=NEXT, min_price=500)
        stale = dict(date=DAY, min_price=900, selected=True, status="stale", eligible_for_recommendation=False)
        self.assert_push(dict(price_calendar=dict(rows=[stale, low]), nearby_dates=[low]))
        for flags in (
            dict(today_uncollected=True), dict(collection_state="panel_missing"),
            dict(collection_state="covered_empty"), dict(eligible_for_recommendation=False),
            dict(historical_reference=True), dict(status="stale"), dict(status="skipped"),
            dict(status="failed"), dict(status="empty"), dict(source_status="skipped_panel_only"),
            dict(source_status="failed_io"), dict(source_status="empty"),
            dict(error_type="CalendarInvalidDeadline"), dict(error_type="CalendarFutureSuccess"),
        ):
            self.assert_push(dict(nearby_dates=[dict(low, **flags)]))
        self.assert_push(dict(nearby_dates=[low]), expected=True)
        self.assert_push(dict(round_trip=True, nearby_dates=[low, 500]))
        self.assert_push(dict(round_trip=True, nearby_dates=[dict(low, roundtrip_total=850)]), expected=True)
        for bad in (0, -1, float("nan"), float("inf"), float("-inf")):
            self.assert_push(dict(nearby_dates=[bad, dict(low, min_price=bad)]))

        fresh = REFRESH.isoformat()
        old = (REFRESH - timedelta(hours=10)).isoformat()
        analysis = dict(
            all_flights=quote(fresh, DAY, 900)["flights"], current_min_price=900, price_range=[900, 900],
            nearby_dates=[dict(date=DAY, selected=True, min_price=900, collected_at=fresh),
                          dict(low, collected_at=old)],
        )
        payload = notifier.build_notification_payload(
            analysis_result=analysis,
            route_info=dict(origin=ORIGIN, destination=DEST, depart_date=DAY, round_trip=False,
                            subscription_id="r98", notification_goals={"primary": "cheaper_date"}),
            source_stats={"juhe": {"count": 1, "status": "成功", "route_type": "domestic"}},
        )
        cal = payload["price_calendar"]
        self.assertEqual([row["status"] for row in cal["rows"]], ["success", "stale"])
        self.assertEqual(cal["savings"], [])
        self.assertNotEqual(payload["push_type"], CHEAPER)
        title, body = notifier.render_email(deepcopy(payload))
        self.assertNotIn("别的日期更便宜", title)
        self.assertTrue(body)
        self.assertTrue(notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content)
        self.assertTrue(notifier.render_detail_html(deepcopy(payload)))

    def test_g06_already_expired_reused_quote_and_direct_source_fetch_mock_contract_stay_consistent(self):
        from tests.test_calendar_price_finiteness import SyntheticSource

        observed = REFRESH - timedelta(hours=6, minutes=30)
        self.scenario("old-panel")
        with patch.object(cache, "datetime", Clock), patch.object(observations, "datetime", Clock), \
                patch.object(cache, "_active_panel_freshness_hours", 8):
            self.seed_panel(observed)
            self.refresh(observed, hit=("panel", "panel"))
            self.assertEqual(self.source.calls, [])
        self.scenario("zero")
        self.refresh(REFRESH, hours=0)
        self.scenario("list")
        with patch.object(calendar, "_source_fetch", return_value=[{"price": 450, "source": "synthetic"}]):
            self.refresh(REFRESH)
        self.scenario("live-clock")
        self.source = SyntheticSource([450])
        simulated = datetime(2030, 3, 1, 12, tzinfo=SHANGHAI_TZ)
        with patch.object(calendar, "_shanghai_now", return_value=simulated):
            self.refresh(simulated, today=simulated)
        self.assertEqual(len(self.source.calls), 1)

    def test_g07_scoped_protected_modules_ast_locks_and_trailing_newlines_hold(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), sum(map(len, AST_DUMP_SCOPES.values())),
                          len(SOURCE_SEGMENT_SCOPES), len(INSPECT)), (52, 15, 23, 36, 2))
        for path, expected in PROTECTED.items():
            raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, path)
        for path, count in ENDINGS.items():
            raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, path)
        for path, names in AST_DUMP_SCOPES.items():
            source = (ROOT / path).read_text(encoding="utf-8-sig")
            module = ast.parse(source)
            functions = {f.name: f for f in module.body if isinstance(f, ast.FunctionDef)}
            for name, expected in names.items():
                actual = ast.dump(functions[name]).encode("utf-8")
                self.assertEqual(hashlib.sha256(actual).hexdigest(), expected, name)
            if path == "analyzer.py":
                for name, expected in SOURCE_SEGMENT_SCOPES.items():
                    segment = ast.get_source_segment(source, functions[name])
                    self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), expected, name)
        for name, expected in INSPECT.items():
            code = inspect.getsource(getattr(analyzer, name))
            self.assertEqual(hashlib.sha256(code.encode("utf-8")).hexdigest(), expected, name)

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_legacy_timeless_calendar_records_hold(self):
        from test_determine_push_type_characterization import DeterminePushTypeCharacterizationTest
        from tests.test_calendar_timestamp_evidence import CalendarTimestampEvidenceTest

        payload = fixture("frozen_email/economy_payload.json")
        push = notifier.render_pushplus_sections(deepcopy(payload))
        texts = (notifier.render_email(deepcopy(payload))[1], notifier.prepare_push_render(push).content,
                 notifier.render_detail_html(deepcopy(payload)))
        self.assertEqual([(len(b), hashlib.sha256(b).hexdigest()) for b in
                          (text.encode("utf-8") for text in texts)], [
            (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        ])
        scenarios = fixture("form_normalization_baseline_v1.json")["scenarios"]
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

        row = calendar._normalized_calendar_record({"min_price": 500})
        self.assertEqual(row["status"], "success")
        self.assertIsNone(row["stale_after"])
        suite = unittest.TestSuite([
            CalendarTimestampEvidenceTest("test_legacy_none_and_unparseable_success_compatibility"),
            DeterminePushTypeCharacterizationTest("test_target_nearby_and_same_day_branches"),
        ])
        result = suite.run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (2, [], [], []))
