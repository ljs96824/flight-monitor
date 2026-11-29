import ast
import unittest
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import notifier
from test_legacy_notification_renderer_retirement import EXPECTED_MAIN_CHAIN_SHA256
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r54_searchapi_source_contracts as r54
from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
from tests import test_r57_mixed_cabin_date_and_price_safety_contracts as r57
from tests import test_r59_cabin_anomaly_and_unbounded_budget_contracts as r59


ROOT = Path(__file__).resolve().parents[1]
HANDOFFS = {
    "tests/test_r51_cross_midnight_window_contracts.py": (
        (18349, "2d916d6f377e501b3000353d5db8ac06d976afc3767ac2dcf3d5ad0f772f1ae7"),
        (18252, "7d6461229018c52ad7dd32d2001a19b8ef6b03e7ceafa7f949af29166e48b508"),
        [(27, "    \"notifier.py\": (663094, \"fb1211339bbfc75789eb40ae0ae0a99807c2d19008e41394735446b8ed090702\"),\n")]),
    "tests/test_r52_unverified_layover_comfort_contracts.py": (
        (18573, "0e6b727b3207884ee7a5bd29d8a17f0dea86243fb15d0ed0782d5c7743f50dc6"),
        (18476, "3b986931d648aaabbabf1ac5df47691ec6ab7a0c5dac95a72f6ee20b1f553ece"),
        [(26, "    \"notifier.py\": (663094, \"fb1211339bbfc75789eb40ae0ae0a99807c2d19008e41394735446b8ed090702\"),\n")]),
    "tests/test_r53_http_retry_classification_contracts.py": (
        (19073, "cd594514bccd76835ff7a5c02a99f6d2bbcf68e72204c1189b88ab345b38002c"),
        (18976, "8261d3a5c31e241ceac641e89a908ce89a3cfec96c8c81f6f6589fef929022ac"),
        [(34, "    \"notifier.py\": (663094, \"fb1211339bbfc75789eb40ae0ae0a99807c2d19008e41394735446b8ed090702\"),\n")]),
    "tests/test_r54_searchapi_source_contracts.py": (
        (28544, "2d7b4a21e69724e0dce9e24cd124bc57fddd6b396329c4bd93f1f7657bac6ffd"),
        (28447, "f683ff7aea1a4caed0fb105df1ac4a1fb2b3840807d8ca78473f10b157e27acc"),
        [(31, "    \"notifier.py\": (663094, \"fb1211339bbfc75789eb40ae0ae0a99807c2d19008e41394735446b8ed090702\"),\n")]),
    "tests/test_r55_cli_exit_and_telemetry_isolation_contracts.py": (
        (26789, "7a7aba011490eec262f9d46f1e7600e0c393d75aa444a00d42810bcbb09a7d7b"),
        (26692, "53beb001fe00bce0e5f3998965cdddf5ffc7f2048b06e094019b6fd8fe56a58f"),
        [(16, "    \"notifier.py\": (663094, \"fb1211339bbfc75789eb40ae0ae0a99807c2d19008e41394735446b8ed090702\"),\n")]),
    "tests/test_r57_mixed_cabin_date_and_price_safety_contracts.py": (
        (20742, "fa31e54e450dee838f1891cb2dacf3c9ea0f664fa18efac5964da4f778185ead"),
        (19114, "a8e60ed2b7099a545558f5926aacc733fcb65293b344e91dc209fb144b120ec5"),
        [(295, "        self.assertEqual(len(files), 27)\n"),
         (316, "        restored = {}\n"),
         (317, "        for transfers in (HANDOFFS, r55.HANDOFFS, r54.HANDOFFS):\n"),
         (318, "            for path,(before,after,insertions) in transfers.items():\n"),
         (319, "                src = restored[path] if path in restored else (ROOT/path).read_text(encoding=\"utf-8\")\n"),
         (320, "                self.assertEqual(digest(src),after,path)\n"),
         (321, "                lines = src.splitlines(keepends=True)\n"),
         (322, "                for index,line in insertions:\n"),
         (323, "                    lines.insert(index,line)\n"),
         (324, "                restored[path] = \"\".join(lines)\n"),
         (325, "                self.assertEqual(digest(restored[path]),before,path)\n"),
         (326, "            restored[path] = lines\n"),
         (327, "        old_cache = '    \"request_cache.py\": (52429, \"806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea\"),\\n'\n"),
         (328, "        old_r51 = '    \"tests/test_r51_cross_midnight_window_contracts.py\": (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\"),\\n'\n"),
         (329, "        for path, insertions, expected in (\n"),
         (330, "            (\"tests/test_r51_cross_midnight_window_contracts.py\", [(38, old_cache)],\n"),
         (331, "             (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\")),\n"),
         (332, "            (\"tests/test_r52_unverified_layover_comfort_contracts.py\", [(26, old_r51), (38, old_cache)],\n"),
         (333, "             (19185, \"caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f\")),\n"),
         (334, "        ):\n"),
         (335, "            lines = restored[path].splitlines(keepends=True)\n"),
         (336, "            for idx, line in insertions:\n"),
         (337, "                lines.insert(idx, line)\n"),
         (338, "            b = \"\".join(lines).encode(\"utf-8\")\n"),
         (339, "            self.assertEqual((len(b), sha256(b).hexdigest()), expected, path)\n")]),
    "tests/test_r58_atomic_replace_contention_contracts.py": (
        (16709, "366553588ae2deaa376469f17118208966bc215368f9369d4b6a788aa8170c9c"),
        (16563, "0059702c0b71f4032bd31e1b1f40967fb90313d2821eba19b56cf1acef935350"),
        [(22, "    \"tests/test_r57_mixed_cabin_date_and_price_safety_contracts.py\": (20742, \"fa31e54e450dee838f1891cb2dacf3c9ea0f664fa18efac5964da4f778185ead\"),\n")]),
    "tests/test_r59_cabin_anomaly_and_unbounded_budget_contracts.py": (
        (12335, "2b14f8a890bf0f6303a7ce746df2dfca9d5e8aa5647e4c6e76a44fe575ba7e0f"),
        (11578, "271794b5a55af42e50e178538ea6b9437c78f59c67c8cfeec6c60375f43a6f35"),
        [(160, "        old = (ROOT / \"tests/test_r58_atomic_replace_contention_contracts.py\").read_text(encoding=\"utf-8\")\n"),
         (161, "        before = (16806, \"73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab\")\n"),
         (162, "        after = (16709, \"366553588ae2deaa376469f17118208966bc215368f9369d4b6a788aa8170c9c\")\n"),
         (163, "        line = '    \"analyzer.py\": (562144, \"96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949\"),\\n'\n"),
         (167, "        lines = old.splitlines(keepends=True)\n"),
         (168, "        if digest(old) == before:\n"),
         (169, "            self.assertEqual(lines.pop(21), line)\n"),
         (170, "            self.assertEqual(digest(\"\".join(lines)), after)\n"),
         (171, "        else:\n"),
         (172, "            self.assertEqual(digest(old), after)\n"),
         (173, "            lines.insert(21, line)\n"),
         (174, "            self.assertEqual(digest(\"\".join(lines)), before)\n")]),
}


def digest(text):
    data = text.encode("utf-8")
    return len(data), sha256(data).hexdigest()


def offer():
    return {"flight_combo": "MU225", "stops": 0, "price": 1900, "source": "juhe",
            "segments": [{"flight_no": "MU225", "airline": "MU", "dep_airport": "PVG", "arr_airport": "KIX",
                          "dep_time": "2026-09-02 23:45", "arr_time": "2026-09-03 05:20"}]}


def plan_for(flight, **profile):
    plan, = notifier._apply_passenger_friendly_to_plans([{"main_flight": flight}], profile)
    return plan


class TestTrack1Timestamps(unittest.TestCase):
    def test_g01_utc_and_offset_collected_timestamps_convert_to_shanghai_while_naive_stays_local(self):
        for field in ("collected_at", "snapshot_time", "fetched_at"):
            for raw, expected in (("2026-09-01T09:00:00Z", "17:00"), ("2026-09-01T09:00:00+00:00", "17:00"),
                                  ("2026-09-01T09:00:00+09:00", "08:00"), ("2026-07-21T18:03:11", "18:03")):
                f = {**offer(), field: raw}
                self.assertEqual(notifier._collected_datetime(f).strftime("%H:%M"), expected)
                self.assertEqual(notifier._collected_time_text(f), expected)
                for text in (notifier._flight_price_text(f), notifier.format_flight_detail(f)):
                    self.assertIn("采集于" + expected, text)
                table = notifier._email_airport_cost_comparison_body({"airport_cost_comparison": [f]})
                self.assertIn(expected + "采集", table)

    def test_g02_missing_or_invalid_flight_collected_timestamp_never_fabricates_wall_clock_now(self):
        class NoNow(datetime):
            @classmethod
            def now(cls, tz=None):
                raise AssertionError("Missing timestamps must not read the wall clock")

        with patch.object(notifier, "datetime", NoNow):
            for f in (offer(), *({**offer(), "collected_at": v} for v in (None, "", True, "bad"))):
                self.assertIsNone(notifier._collected_datetime(f))
                self.assertEqual(notifier._collected_time_text(f), "时间待确认")
                for text in (notifier._flight_price_text(f), notifier.format_flight_detail(f)):
                    self.assertIn("采集时间待确认", text)
                    self.assertNotIn("采集于", text)
            self.assertIsNone(notifier._collected_datetime(False))
            self.assertIsInstance(notifier._flight_price_text(None), str)

    def test_g03_message_collected_time_and_freshness_helpers_convert_utc_and_never_fabricate_now(self):
        f = {"collected_at": "2026-09-01T09:05:00Z"}
        for analysis, route in (({"all_flights": [f]}, {}), ({}, f), (f, {}),
                                *(({"round_trip_analysis": {key: [{"return": f}]}}, {})
                                  for key in ("top_combinations", "combinations")),
                                *(({key: leg}, {}) for key in ("outbound_analysis", "return_analysis")
                                  for leg in ({"all_flights": [f]}, f))):
            self.assertEqual(notifier._message_collected_time(analysis, route), "2026-09-01 17:05")
        cycle = {}
        cycle.update(outbound=cycle, return_flight=f)
        self.assertEqual(notifier._collected_time_text(cycle), "17:05")
        self.assertEqual(notifier._message_collected_time(None, False), "时间待确认")
        for key in ("collected_at", "run_started_at"):
            self.assertEqual(notifier._payload_freshness_text({key: f["collected_at"]}), "2026-09-01 17:05采集")
        for unknown in ("时间待确认", "采集时间待确认"):
            self.assertEqual(notifier._payload_freshness_text({"collected_at": unknown}), "采集时间待确认")
            self.assertEqual(notifier._pushplus_freshness_line({"collected_at": unknown}),
                             "价格更新:采集时间待确认,建议30分钟内验证")


class TestTrack2Daytime(unittest.TestCase):
    def test_g04_segment_only_red_eye_and_out_of_window_flights_never_receive_daytime_or_elderly_tags(self):
        for dep, arr in (("23:30", "05:30"), ("06:30", "09:15"), ("20:30", "22:10"), ("19:30", "01:15")):
            f = {"stops": 0, "segments": [{"dep_time": dep, "arr_time": arr}]}
            self.assertFalse(notifier._flight_is_daytime_enough(f))
            tags = plan_for(f, has_elderly=True)["tags"]
            for tag in ("白天直飞", "老人友好"):
                self.assertNotIn(tag, tags)

    def test_g05_missing_or_partial_flight_times_fail_closed_for_daytime_and_combined_friendly_tag(self):
        for f in ({}, {"departure_time": "12:30"}, {"segments": [{"arr_time": "16:00"}]},
                  {"segments": [None]}, {"segments": [{"dep_time": "invalid", "arr_time": "16:00"}]}, None):
            self.assertFalse(notifier._flight_is_daytime_enough(f))
            self.assertNotIn("亲子·老人友好", plan_for(f, has_child=True, has_elderly=True)["tags"])

    def test_g06_segment_only_bounds_and_multi_segment_endpoints_are_evaluated_accurately(self):
        for dep, arr, ok in (("08:00", "09:00", True), ("20:59", "21:59", True),
                             ("07:59", "10:00", False), ("10:00", "22:30", False)):
            self.assertEqual(notifier._flight_is_daytime_enough(
                {"segments": [{"dep_time": dep, "arr_time": arr}]}), ok)
        f = {"segments": [{"departure_time": "09:10", "arrival_time": "12:30"},
                          {"departure_time": "13:30", "arrival_time": "22:30"}]}
        self.assertFalse(notifier._flight_is_daytime_enough(f))
        self.assertTrue(notifier._flight_is_daytime_enough({**f, "arrival_time": "19:10"}))


class TestTrack3BudgetAndCarriers(baggage.ContractBase):
    def test_g07_action_zone_label_and_range_enforce_max_budget_precedence_and_ignore_invalid_caps(self):
        for price, target, cap, expected in ((1900, 2000, 1500, "不建议购买"),
                                             (1040, 1000, 1020, "不建议购买"),
                                             (1400, 2000, 1500, "强烈建议购买")):
            self.assertEqual(notifier._action_zone_label(price, target, cap), expected)
            ranges = notifier._payload_action_range(price, target, cap)
            self.assertEqual(ranges["current_label"], expected)
            current, = (s for s in notifier._action_threshold_lines(price, target, cap) if s.startswith("当前价格"))
            self.assertIn("【" + expected + "】", current)
            self.assertTrue(all(r["max"] <= cap if r["max"] is not None else r["min"] == cap
                                for r in ranges["ranges"]))
        for invalid in (None, -100, 0, True, float("inf"), float("nan")):
            self.assertEqual(notifier._action_zone_label(invalid, 1000, 1200), "暂无有效价格")
            rng = notifier._payload_action_range(1050, 1000, invalid)
            self.assertIsNone(rng["max"])
            self.assertEqual(rng, notifier._payload_action_range(1050, 1000, None))
            self.assertEqual(rng["current_label"], "仍值得购买")

    def test_g08_build_notification_payload_and_three_renderers_keep_utc_red_eye_and_cap_precedence_consistent(self):
        route = {"origin": "PVG", "destination": "KIX", "depart_date": "2026-09-02",
                 "target_price": 2000, "max_budget": 1500}
        for stamp, expected in (("2026-09-01T09:05:00Z", "17:05"), (None, "时间待确认")):
            flight = offer()
            if stamp:
                flight["collected_at"] = stamp
            analysis = {"all_flights": [flight], "passenger_profile": {"has_elderly": True}}
            payload = notifier.build_notification_payload(analysis, route_info=route, price_history=[])
            self.assertEqual(payload["action_range"]["current_label"], "不建议购买")
            self.assertTrue(payload["passenger_profile"]["has_elderly"])
            self.assertTrue(payload["recommended_plans"])
            for body in (notifier.render_email(payload)[1],
                         notifier.prepare_push_render(notifier.render_pushplus_sections(payload)).content,
                         notifier.render_detail_html(payload)):
                self.assertIn(expected, body)
                for forbidden in ("09:05", "白天直飞", "老人友好"):
                    self.assertNotIn(forbidden, body)


class TestTrack4Guards(unittest.TestCase):
    def test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact(self):
        restored = {}
        modes = set()
        for path, (before, after, insertions) in HANDOFFS.items():
            src = (ROOT / path).read_text(encoding="utf-8")
            lines = src.splitlines(keepends=True)
            if digest(src) == before:
                modes.add("baseline")
                for index, line in reversed(insertions):
                    self.assertEqual(lines.pop(index), line, path)
                self.assertEqual(digest("".join(lines)), after, path)
                restored[path] = src
            else:
                modes.add("candidate")
                self.assertEqual(digest(src), after, path)
                for index, line in insertions:
                    lines.insert(index, line)
                restored[path] = "".join(lines)
                self.assertEqual(digest(restored[path]), before, path)
        self.assertEqual(len(modes), 1)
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

        r59.TestTrack4Guards(self._testMethodName).debug()
        protected = set(r55.PROTECTED_FILES) | {"main.py", "domestic_fare_rules.py", "price_estimator.py"}
        self.assertEqual(len(protected - {"notifier.py"}), 26)
        analyzer = (ROOT / "analyzer.py").read_text(encoding="utf-8")
        self.assertEqual(digest(analyzer), (564788, "24234da77aafe5cf35dddb3eed78439248acb948a7f40c5f3b2ea9f6450e2ced"))
        self.assertEqual(len(analyzer) - len(analyzer.rstrip("\n")), 7)
        source = (ROOT / "notifier.py").read_text(encoding="utf-8")
        self.assertEqual(len(source) - len(source.rstrip("\n")), 18)
        for text, locks in ((analyzer, {
                "detect_price_anomalies": "d42ce8b6c0e0a1a5e993b02131c7b8a6c9c5475a958d1012c4acd9d1dd65d102",
                "price_tolerance_advice": "d697d065d747ab5af24de6b1ba0e5da83a1892653cd74dd31c2108de9a834c87",
                "calc_execution_grade": "506fecd145fea79595ad616d2d1c351eedcef9478c5c9f2ba1dafa009d364479",
                "generate_decision_summary": "790cc5af00112d03afbd40f2533adcf8a58d23df840ff29700baedccf81a491e",
                "evaluate_purchase_budget": "b825ff8a5ad40989462cadf96124ef5b1ade73e749dbe27115fd6be21c6ab268"}),
                (source, {**EXPECTED_MAIN_CHAIN_SHA256,
                          "_round_trip_combo_tags": "911c1e261ba56ab11aa8b491db0ed4d9d9168c709b471baf715db1c9e97f6ec4"})):
            nodes = {n.name: n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef)}
            for name, expected in locks.items():
                self.assertEqual(digest(ast.get_source_segment(text, nodes[name]))[1], expected, name)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        r59.TestTrack4Guards(self._testMethodName).debug()


if __name__ == "__main__":
    unittest.main()
