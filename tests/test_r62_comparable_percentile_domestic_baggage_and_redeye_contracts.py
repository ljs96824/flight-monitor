"""R62: comparable observations, positive baggage evidence and explicit redeye vetoes."""
import ast
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from html import unescape
from unittest.mock import patch

import analyzer
import notifier
from companion_constraints import derive_companion_constraints
from tests import test_r39_custom_time_window_contracts as r39
from tests import test_r61_price_estimator_missing_price_and_baggage_contracts as r61

ROOT, digest = r61.ROOT, r61.digest
r54, r55, r56, r57, r58, r60 = r61.r54, r61.r55, r61.r56, r61.r57, r61.r58, r61.r60
TZ8 = timezone(timedelta(hours=8))
TODAY = date(2026, 9, 1)
MID = datetime(2026, 9, 1, tzinfo=TZ8)
BAG_TAGS = {"家庭友好", "亲子友好", "行李明确"}
CHILD = {"comfort": "high", "passenger_profile": {"has_child": True}}
HANDOFFS = {'tests/test_r50_history_window_and_juhe_timestamp_contracts.py': ((16011,
                                                                    '42551bc267b7607a9d9b1310bb7a3700fc84e08212b7a41b8632c0b1d3330afb'),
                                                                   (15909,
                                                                    '22148b00a31fabb0dcd7db87116121a36cce25b11d9fcf4437271b21013d5306'),
                                                                   [(43,
                                                                     '        "conditional_percentile": '
                                                                     '"ae63ab43033c209f0c7cd43996373cc62b9b21ebf28a85bbbfd90e4c47df234b",\n')]),
 'tests/test_r51_cross_midnight_window_contracts.py': ((18252, '7d6461229018c52ad7dd32d2001a19b8ef6b03e7ceafa7f949af29166e48b508'),
                                                       (18150, 'b8f223d42d013605e39f0d0079218c6ea138ef41a59efca35a5008c3dd71cf6c'),
                                                       [(58,
                                                         '        "conditional_percentile": '
                                                         '"ae63ab43033c209f0c7cd43996373cc62b9b21ebf28a85bbbfd90e4c47df234b",\n')]),
 'tests/test_r52_unverified_layover_comfort_contracts.py': ((18476,
                                                             '3b986931d648aaabbabf1ac5df47691ec6ab7a0c5dac95a72f6ee20b1f553ece'),
                                                            (18374,
                                                             '94c8326206593f64f9cd032f4abe8ff33e89e5e81bc9544a1fdc270461d3110d'),
                                                            [(64,
                                                              '        "conditional_percentile": '
                                                              '"ae63ab43033c209f0c7cd43996373cc62b9b21ebf28a85bbbfd90e4c47df234b",\n')]),
 'tests/test_r53_http_retry_classification_contracts.py': ((18976,
                                                            '8261d3a5c31e241ceac641e89a908ce89a3cfec96c8c81f6f6589fef929022ac'),
                                                           (18776,
                                                            'c52dd2b9d692ca55df713be063bcb94ca04c182955cad90d5c5384921877675a'),
                                                           [(69,
                                                             '        "make_domestic_tags": '
                                                             '"39ad7e2d0fcdd25fafa51833fd8bd23890ecfdfb9862f1857092083ab25c4dce",\n'),
                                                            (71,
                                                             '        "conditional_percentile": '
                                                             '"ae63ab43033c209f0c7cd43996373cc62b9b21ebf28a85bbbfd90e4c47df234b",\n')]),
 'tests/test_r54_searchapi_source_contracts.py': ((28447, 'f683ff7aea1a4caed0fb105df1ac4a1fb2b3840807d8ca78473f10b157e27acc'),
                                                  (28247, 'fe07945b321ebf61160d2de47191979687ae299dbae673c0123c4d464f928017'),
                                                  [(70,
                                                    '        "make_domestic_tags": '
                                                    '"39ad7e2d0fcdd25fafa51833fd8bd23890ecfdfb9862f1857092083ab25c4dce",\n'),
                                                   (72,
                                                    '        "conditional_percentile": '
                                                    '"ae63ab43033c209f0c7cd43996373cc62b9b21ebf28a85bbbfd90e4c47df234b",\n')]),
 'tests/test_r55_cli_exit_and_telemetry_isolation_contracts.py': ((26692,
                                                                   '53beb001fe00bce0e5f3998965cdddf5ffc7f2048b06e094019b6fd8fe56a58f'),
                                                                  (26285,
                                                                   'b044e2ab10b0f541e5147f84a102b3dc9e8860f976d22461c21c9175635992e6'),
                                                                  [(38,
                                                                    '    '
                                                                    '"tests/test_r50_history_window_and_juhe_timestamp_contracts.py": '
                                                                    '(16011, '
                                                                    '"42551bc267b7607a9d9b1310bb7a3700fc84e08212b7a41b8632c0b1d3330afb"),\n'),
                                                                   (58,
                                                                    '        "make_domestic_tags": '
                                                                    '"39ad7e2d0fcdd25fafa51833fd8bd23890ecfdfb9862f1857092083ab25c4dce",\n'),
                                                                   (60,
                                                                    '        "conditional_percentile": '
                                                                    '"ae63ab43033c209f0c7cd43996373cc62b9b21ebf28a85bbbfd90e4c47df234b",\n'),
                                                                   (390,
                                                                    '        self.assertEqual(sum(map(len, SCOPES.values())), '
                                                                    '53)\n')]),
 'tests/test_r60_notifier_timestamp_daytime_and_zone_contracts.py': ((16745,
                                                                      '75f5458b7157e261e7a9ddc150fa487f842e0252c7dcfbdf59dea6c5140f9a05'),
                                                                     (16624,
                                                                      'ef1737e57a2117e1a4811ecd2c9398e8fbe429ca777b11dd9ec1176af48cb35b'),
                                                                     [(222,
                                                                       '        self.assertEqual(digest(analyzer), (564788, '
                                                                       '"24234da77aafe5cf35dddb3eed78439248acb948a7f40c5f3b2ea9f6450e2ced"))\n')]),
 'tests/test_r61_price_estimator_missing_price_and_baggage_contracts.py': ((21930,
                                                                            '0fe3e365842b54472f6768cce19ebe88aa2057b513ca1e4fc15d197c9dba5011'),
                                                                           (18335,
                                                                            '2b1affced1793a8bc11fcbd5a3ff67f8c489a7e914d00fe6b11f89b7a2bd9d48'),
                                                                           [(236, '        restored = {}\n'),
                                                                            (237, '        modes = set()\n'),
                                                                            (238,
                                                                             '        for path, (before, after, insertions) in '
                                                                             'HANDOFFS.items():\n'),
                                                                            (239,
                                                                             '            src = '
                                                                             '(ROOT/path).read_text(encoding="utf-8")\n'),
                                                                            (240, '            lines = src.splitlines(True)\n'),
                                                                            (241, '            if digest(src) == before:\n'),
                                                                            (242, '                modes.add("baseline")\n'),
                                                                            (243,
                                                                             '                for i, line in '
                                                                             'reversed(insertions):\n'),
                                                                            (244,
                                                                             '                    self.assertEqual(lines.pop(i), '
                                                                             'line, path)\n'),
                                                                            (245,
                                                                             '                '
                                                                             'self.assertEqual(digest("".join(lines)), after, '
                                                                             'path)\n'),
                                                                            (246, '                restored[path] = src\n'),
                                                                            (247, '            else:\n'),
                                                                            (248, '                modes.add("candidate")\n'),
                                                                            (249,
                                                                             '                self.assertEqual(digest(src), after, '
                                                                             'path)\n'),
                                                                            (250, '                for i, line in insertions:\n'),
                                                                            (251, '                    lines.insert(i, line)\n'),
                                                                            (252,
                                                                             '                restored[path] = "".join(lines)\n'),
                                                                            (253,
                                                                             '                '
                                                                             'self.assertEqual(digest(restored[path]), before, '
                                                                             'path)\n'),
                                                                            (254, '        self.assertEqual(len(modes), 1)\n'),
                                                                            (255,
                                                                             '        for path, (before, after, insertions) in '
                                                                             'r60.HANDOFFS.items():\n'),
                                                                            (256,
                                                                             '            src = restored[path] if path in restored '
                                                                             'else (ROOT/path).read_text(encoding="utf-8")\n'),
                                                                            (257,
                                                                             '            self.assertEqual(digest(src), after, '
                                                                             'path)\n'),
                                                                            (258, '            lines = src.splitlines(True)\n'),
                                                                            (259, '            for i, line in insertions:\n'),
                                                                            (260, '                lines.insert(i, line)\n'),
                                                                            (261, '            restored[path] = "".join(lines)\n'),
                                                                            (262,
                                                                             '            self.assertEqual(digest(restored[path]), '
                                                                             'before, path)\n'),
                                                                            (263,
                                                                             '        path = '
                                                                             '"tests/test_r58_atomic_replace_contention_contracts.py"\n'),
                                                                            (264,
                                                                             '        old = '
                                                                             'restored[path].splitlines(keepends=True)\n'),
                                                                            (265,
                                                                             '        old.insert(21, \'    "analyzer.py": (562144, '
                                                                             '"96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949"),\\n\')\n'),
                                                                            (266,
                                                                             '        self.assertEqual(digest("".join(old)), (16806, '
                                                                             '"73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab"))\n'),
                                                                            (267,
                                                                             '        for transfers in (r57.HANDOFFS, r55.HANDOFFS, '
                                                                             'r54.HANDOFFS):\n'),
                                                                            (268,
                                                                             '            for path, (before, after, insertions) in '
                                                                             'transfers.items():\n'),
                                                                            (269,
                                                                             '                src = restored[path] if path in '
                                                                             'restored else (ROOT / '
                                                                             'path).read_text(encoding="utf-8")\n'),
                                                                            (270,
                                                                             '                self.assertEqual(digest(src), after, '
                                                                             'path)\n'),
                                                                            (271,
                                                                             '                lines = '
                                                                             'src.splitlines(keepends=True)\n'),
                                                                            (272, '                for index, line in insertions:\n'),
                                                                            (273, '                    lines.insert(index, line)\n'),
                                                                            (274,
                                                                             '                restored[path] = "".join(lines)\n'),
                                                                            (275,
                                                                             '                '
                                                                             'self.assertEqual(digest(restored[path]), before, '
                                                                             'path)\n'),
                                                                            (276,
                                                                             '        old_cache = \'    "request_cache.py": (52429, '
                                                                             '"806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea"),\\n\'\n'),
                                                                            (277,
                                                                             "        old_r51 = '    "
                                                                             '"tests/test_r51_cross_midnight_window_contracts.py": '
                                                                             '(18827, '
                                                                             '"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82"),\\n\'\n'),
                                                                            (278, '        for path, insertions, expected in (\n'),
                                                                            (279,
                                                                             '                '
                                                                             '("tests/test_r51_cross_midnight_window_contracts.py", '
                                                                             '[(38, old_cache)],\n'),
                                                                            (280,
                                                                             '                 (18827, '
                                                                             '"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82")),\n'),
                                                                            (281,
                                                                             '                '
                                                                             '("tests/test_r52_unverified_layover_comfort_contracts.py", '
                                                                             '[(26, old_r51), (38, old_cache)],\n'),
                                                                            (282,
                                                                             '                 (19185, '
                                                                             '"caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f"))):\n'),
                                                                            (283,
                                                                             '            lines = '
                                                                             'restored[path].splitlines(keepends=True)\n'),
                                                                            (284, '            for index, line in insertions:\n'),
                                                                            (285, '                lines.insert(index, line)\n'),
                                                                            (286,
                                                                             '            self.assertEqual(digest("".join(lines)), '
                                                                             'expected, path)\n'),
                                                                            (287,
                                                                             '        '
                                                                             'r60.TestTrack4Guards(self._testMethodName).debug()\n'),
                                                                            (292, '        self.assertEqual(len(files), 26)\n'),
                                                                            (295,
                                                                             '        files["analyzer.py"] = (564788, '
                                                                             '"24234da77aafe5cf35dddb3eed78439248acb948a7f40c5f3b2ea9f6450e2ced")\n'),
                                                                            (296, '        self.assertEqual(len(files), 29)\n'),
                                                                            (302, '        self.assertEqual(remaining, 69)\n'),
                                                                            (303,
                                                                             '        self.assertEqual(remaining + '
                                                                             'len(r58.SOURCE_LOCKS) + 3 + '
                                                                             'len(r60.EXPECTED_MAIN_CHAIN_SHA256) + 6, 89)\n')])}
SCOPE_HASHES = {
    "price_estimator.py": {
        "_has_confirmed_checked_bag": "15142cc226891c20daf3e6389331c8af9ed93afbc76c04e1bac3c4ebf9034d3a",
        "calc_transaction_price": "4da48159b2bf68e97ea40f3e4648a48d93726bf88c0b7efa7a8bd785aa384e19",
        "build_display_prices": "2d2827abf6a076dfff54f64f120f82c346174f008a3eadec5873e0c9ff85f769",
        "build_passenger_price_breakdown": "e937415b4c5508361ef1e7103a173175904d40d0cade91a49e05df71c24f9e42",
        "build_price_tiers": "8ae3e9d5c12dfc8c4bdcdce72b80237bc1bed1acd2b3650de9bbb4132f523b6e",
        "round_display_price": "8471ed1ac555b258c1f3d3fb5f714b1c70fd5f4baea2cae8a3fda754ff58b2c8"
    },
    "analyzer.py": {
        "_depart_timestamp": "188ea6b83bc4bb5efb8f35734b8c0d8a19026a9f871912f086952346dba33e63",
        "_comparable_window_prices": "1401da9f09ea80b0ea640e7ca4a8f632271ab7ae3a26234fad04886cf501d901",
        "conditional_percentile": "d576bffac8979423f33e48d430f078949831ecb702f36142ff9332408919ef40",
        "_reason": "ad51173d29a9a9abdab4e6c989300620fcf5f7021d0ced3e1eec32f8170eaef0",
        "generate_signal_v2": "6d4b3aaf2a48af0be2053ca304ad2e891768d6ac6d98433f4ac1f0f7e29a7a76",
        "make_domestic_tags": "c234314746db71bd73b8f6af73da8a7a7586441ffd0a05b5f67365bd1a1a6b48"
    },
    "companion_constraints.py": {
        "_explicitly_false": "7f56c0b797f7a0a0dd5d390b4e7e9faa709e32426e45864e5e139d9cfdaf1d11",
        "derive_companion_constraints": "c5fe2af01257a84ad609b89bc29f8e3258b559ec98b7aea1ce1ef4fc93070510"
    }
}


def points(n, price, offset=0):
    return [[(MID + timedelta(days=offset, minutes=i)).timestamp(), price] for i in range(n)]


def domestic(carrier="OQ", hour="10:00"):
    number = carrier + "2311"
    f = r39.flight(hour, "13:00", number)
    f.update(airline=carrier, airlines=[carrier], flight_no=number, route_type="domestic",
             departure_airport="PVG", arrival_airport="PEK", route_summary="PVG-PEK", price=680)
    f["segments"][0].update(airline=carrier, arr_airport="PEK")
    return f


class TestTrack1ComparableWindowPercentile(unittest.TestCase):
    @patch.object(analyzer, "shanghai_today", return_value=TODAY)
    def test_g01_conditional_percentile_requires_ten_comparable_window_samples_and_never_mixes_distant_lead_times(self, _today):
        for zone in (TZ8, timezone.utc):
            class WallClock(datetime):
                def timestamp(self):
                    if self.tzinfo is None:
                        return self.replace(tzinfo=zone).timestamp()
                    return super().timestamp()

            with patch.object(analyzer, "datetime", WallClock):
                far = points(15, 800, -30)
                for n in range(10):
                    self.assertIsNone(analyzer.conditional_percentile(1200, far + points(n, 1500), 30))
                self.assertEqual(analyzer._depart_timestamp(30), (MID + timedelta(days=30)).timestamp())
                edge = points(1, 1500, -7) + points(8, 1500) + points(1, 1500, 7)
                for price, expected in ((1400, 0), (1500, 100)):
                    self.assertEqual(analyzer.conditional_percentile(price, far + edge, 30), expected)

    @patch.object(analyzer, "shanghai_today", return_value=TODAY)
    def test_g02_conditional_percentile_rejects_missing_nonpositive_bool_and_nonfinite_inputs(self, _today):
        valid = points(10, 1200)
        invalid = (None, "", 0, -100, True, False, float("nan"), float("inf"), 10**400)
        for bad in invalid:
            self.assertIsNone(analyzer.conditional_percentile(bad, valid, 30))
            for malformed in ([bad, 1100], [valid[-1][0], bad]):
                self.assertIsNone(analyzer.conditional_percentile(1200, valid[:9] + [malformed], 30))
        for bad in (None, "", -100, True, False, 1.5, float("nan"), float("inf"), 10**400):
            self.assertIsNone(analyzer.conditional_percentile(1200, valid, bad))
        self.assertEqual(analyzer._comparable_window_prices(
            [valid[-1], None, [], {}, [100], [valid[0][0], 1300], *points(1, 1500, -30)], 30),
            ([1300, 1200], 3))

    @patch.object(analyzer, "shanghai_today", return_value=TODAY)
    def test_g03_generate_signal_v2_and_analyze_suppress_percentile_buy_and_disclose_sparse_window(self, _today):
        history = points(15, 1800, -30) + points(2, 1500) + points(1, 950, 1)
        records = [{"snapshot_time": datetime.fromtimestamp(t, TZ8).isoformat(), "price": p} for t, p in history]
        for wait in (10, -10):
            with patch.object(analyzer, "waiting_value", return_value=wait), \
                    patch.object(analyzer, "get_target_history", return_value=records), \
                    patch.object(analyzer, "get_latest_alternatives", return_value=[]):
                signal, reason = analyzer.generate_signal_v2(950, history, [950, 950], 30, {}, {})
                self.assertEqual(signal, "hold")
                result = analyzer.analyze(None, "PVG-PEK", "2026-10-01", "OQ2311")
                self.assertEqual((result["signal"], result["percentile"], result.get("percentile_window_samples")),
                                 ("hold", None, 3))
                self.assertIs(result.get("percentile_degraded"), True)
                for why in (reason, result["signal_reason"]):
                    self.assertIn("同条件窗口（提前30天±7天）样本不足（3/10", why)
                    self.assertIn("未混用跨提前期历史分位", why)
                for days, prices in ((7, [950, 950]), (20, [800, 1000])):
                    self.assertEqual(analyzer.generate_signal_v2(950, history, prices, days, {}, {})[0], "buy_now")


class TestTrack2DomesticBaggageTagsAndCompanionRedeye(r61.baggage.ContractBase):
    def test_g04_make_domestic_tags_requires_boolean_true_baggage_for_clarity_and_family_tags(self):
        # The display has four slots: use a direct family itinerary and a connecting elder itinerary.
        for carrier, override in (("OQ", {}), ("9C", {}), ("KN", {}), ("CA", {}), ("MU", {}),
                                  *(("OQ", {"baggage": {"included": v}}) for v in (None, False, 1, "unknown"))):
            shown = set()
            for profile, stops in ((CHILD, 0), ({"passenger_profile": {"has_elderly": True}}, 1)):
                f = domestic(carrier)
                f["stops"] = stops
                if override:
                    f["fare_rules"] = override
                shown.update(analyzer.make_domestic_tags(f, profile, lowest_price=500))
            self.assertEqual(shown & BAG_TAGS, BAG_TAGS if carrier in ("CA", "MU") else set(), (carrier, override))

    def test_g05_derive_companion_constraints_ignores_blank_or_unset_allow_redeye_for_unlimited_time(self):
        base = {"departure_time_policy": "any", "time_preference": "unlimited"}
        for value in (None, "", "   ", "any", [], {}, True, "true", "1", 1):
            self.assertNotIn("no_redeye", derive_companion_constraints({**base, "allow_redeye": value}))
        for value in (False, 0, "0", "false", "FALSE", "no", "off", "unchecked"):
            self.assertIn("no_redeye", derive_companion_constraints({**base, "allow_redeye": value}))
        for field in base:
            for value in ("no_redeye", "daytime"):
                self.assertIn("no_redeye", derive_companion_constraints({**base, field: value}))

    def test_g06_unlimited_subscription_without_explicit_redeye_disallow_preserves_redeye_candidates(self):
        for value, allow in (("", True), ("false", False)):
            prefs = {"time_preference": "unlimited", "time_preference_mode": "unlimited",
                     "departure_time_policy": "any", "red_eye": "accept", "allow_redeye": value}
            derived = derive_companion_constraints(prefs)
            self.assertEqual("no_redeye" in derived, not allow)
            sub = analyzer.apply_default_rules({"monitor_mode": "precise", "soft_preferences": {
                **prefs, "companion_constraints": derived}, "hard_constraints": dict(prefs)})
            self.assertEqual(sub["hard_constraints"]["time_preference"], "unlimited" if allow else "no_redeye")
            result = analyzer.analyze_all_flights([r39.flight("01:30", "08:00", "NH100")],
                                                  user_preferences=sub["soft_preferences"],
                                                  hard_constraints=sub["hard_constraints"])
            self.assertEqual([f["flight_combo"] for f in result["all_flights"]], ["NH100"] if allow else [])
            self.assertEqual([f["flight_combo"] for f in result.get("excluded_flights", [])], [] if allow else ["NH100"])


class TestTrack3EndToEndDeliveryHonesty(r61.baggage.ContractBase):
    def test_g07_domestic_unknown_carrier_family_notification_does_not_claim_baggage_clarity_tag(self):
        f = domestic()
        self.assertNotIn("fare_rules", f)
        f["domestic_tags"] = analyzer.make_domestic_tags(f, CHILD)
        self.assertIsNone(f["fare_rules"]["baggage"]["included"])
        for tag in BAG_TAGS:
            self.assertNotIn(tag, f["domestic_tags"])
            self.assertNotIn(tag, notifier._flight_status_tags(f))
        payload = notifier.build_notification_payload(
            {"all_flights": [f]},
            route_info={"origin": "PVG", "destination": "PEK", "depart_date": "2026-12-01", "route_type": "domestic"},
            subscription={"preferences": {"passengers": {"adult": 2}},
                          "soft_preferences": {"travel_scenario": "tourism"}, "route_type": "domestic"}, price_history=[])
        self.assertTrue(payload["recommended_plans"])
        failures = {}
        for channel, raw in (
                ("email", notifier.render_email(payload)[1]),
                ("pushplus", notifier.prepare_push_render(notifier.render_pushplus_sections(payload)).content),
                ("detail", notifier.render_detail_html(payload))):
            visible = unescape(re.sub(r"<[^>]+>", " ", raw))
            self.assertIn("OQ2311", visible, channel)
            self.assertNotRegex(visible, r"(?<![A-Za-z])(?:None|nan)(?![A-Za-z])")
            for tag in sorted(BAG_TAGS):
                at = visible.find(tag)
                if at != -1:
                    failures[channel, tag] = visible[max(0, at-20):at+24]
        self.assertEqual(failures, {})

    @patch.object(analyzer, "shanghai_today", return_value=TODAY)
    def test_g08_google_insights_and_roundtrip_or_oneway_analysis_keep_comparable_percentile_honest(self, _today):
        insights = {"price_level": "low", "typical_price_range": [900, 1400]}
        for n, expected in ((9, None), (10, 50.0)):
            hist = points(15, 300, -30) + points(5, 900) + points(n-5, 1000)
            result = analyzer.analyze_with_google_insights({**insights, "price_history": hist}, 950)
            self.assertEqual(result["historical_percentile"], expected)
            self.assertEqual(result["price_level"], "low")
            self.assertEqual(result["typical_price_range"], [900, 1400])


class TestTrack4Guards(unittest.TestCase):
    def test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact(self):
        restored = {}
        modes = set()
        for path, (before, after, insertions) in HANDOFFS.items():
            src = (ROOT/path).read_text(encoding="utf-8")
            lines = src.splitlines(True)
            if digest(src) == before:
                modes.add("baseline")
                for i, line in reversed(insertions):
                    self.assertEqual(lines.pop(i), line, path)
                self.assertEqual(digest("".join(lines)), after, path)
                restored[path] = src
            else:
                modes.add("candidate")
                self.assertEqual(digest(src), after, path)
                for i, line in insertions:
                    lines.insert(i, line)
                restored[path] = "".join(lines)
                self.assertEqual(digest(restored[path]), before, path)
        self.assertEqual(len(modes), 1)
        for path, (before, after, insertions) in (*r61.HANDOFFS.items(), *r60.HANDOFFS.items()):
            src = restored[path] if path in restored else (ROOT/path).read_text(encoding="utf-8")
            self.assertEqual(digest(src), after, path)
            lines = src.splitlines(True)
            for i, line in insertions:
                lines.insert(i, line)
            restored[path] = "".join(lines)
            self.assertEqual(digest(restored[path]), before, path)
        path = "tests/test_r58_atomic_replace_contention_contracts.py"
        old = restored[path].splitlines(keepends=True)
        old.insert(21, '    "analyzer.py": (562144, "96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949"),\n')
        self.assertEqual(digest("".join(old)), (16806, "73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab"))
        for transfers in (r57.HANDOFFS, r55.HANDOFFS, r54.HANDOFFS):
            for path, (before, after, insertions) in transfers.items():
                src = restored[path] if path in restored else (ROOT / path).read_text(encoding="utf-8")
                self.assertEqual(digest(src), after, path)
                lines = src.splitlines(keepends=True)
                for index, line in insertions:
                    lines.insert(index, line)
                restored[path] = "".join(lines)
                self.assertEqual(digest(restored[path]), before, path)
        old_cache = '    "request_cache.py": (52429, "806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea"),\n'
        old_r51 = '    "tests/test_r51_cross_midnight_window_contracts.py": (18827, "c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82"),\n'
        for path, insertions, expected in (
                ("tests/test_r51_cross_midnight_window_contracts.py", [(38, old_cache)],
                 (18827, "c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82")),
                ("tests/test_r52_unverified_layover_comfort_contracts.py", [(26, old_r51), (38, old_cache)],
                 (19185, "caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f"))):
            lines = restored[path].splitlines(keepends=True)
            for index, line in insertions:
                lines.insert(index, line)
            self.assertEqual(digest("".join(lines)), expected, path)
        r61.TestTrack4Guards(self._testMethodName).debug()
        r60.TestTrack4Guards(self._testMethodName).debug()
        files = {**{k: v for k, v in r55.PROTECTED_FILES.items()
                    if k != "tests/test_r50_history_window_and_juhe_timestamp_contracts.py"},
                 "main.py": (178961, "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3"),
                 "domestic_fare_rules.py": (8262, "e08504195c70fc3806fe29f6d9aae2505673aaa67e8f446fc9e037a8bbe2539e"),
                 "notifier.py": (665266, "b3d1c0d57dd9a86dbdbcc05736b486b474db15bc7ef18a6c74b7bb1c302c4bbe")}
        files.update(r58.EXTRA)
        files["atomic_json_store.py"] = (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71")
        files["price_estimator.py"] = (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f")
        files["project_time.py"] = (474, "075b6a553e6208c657c2281b8ba36ee8b22402c4489f11e6c70253413bca25d5")
        self.assertEqual(len(files), 29)
        for path, expected in files.items():
            self.assertEqual(digest((ROOT/path).read_text(encoding="utf-8")), expected, path)
        if "candidate" in modes:
            scopes = {**r55.SCOPES, **r56.EXTRA_SCOPES, ("mixed_cabin.py", None): r57.SOURCE_LOCKS}
            self.assertEqual(sum(map(len, scopes.values())), 67)
        for path, locks in SCOPE_HASHES.items():
            if path == "price_estimator.py" or "candidate" in modes:
                src = (ROOT/path).read_text(encoding="utf-8")
                nodes = {n.name: n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
                for name, expected in locks.items():
                    self.assertEqual(digest(ast.get_source_segment(src, nodes[name]))[1], expected, name)
        for path, count in (("analyzer.py", 7), ("companion_constraints.py", 1), ("price_estimator.py", 1),
                            ("notifier.py", 18), ("project_time.py", 1)):
            src = (ROOT/path).read_text(encoding="utf-8")
            self.assertEqual(len(src) - len(src.rstrip("\n")), count, path)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        r61.TestTrack4Guards(self._testMethodName).debug()


if __name__ == "__main__":
    unittest.main()
