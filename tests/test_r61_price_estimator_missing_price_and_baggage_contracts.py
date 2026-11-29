"""R61: require an actual base fare and explicit free checked-bag evidence."""
import ast
import re
import unittest
from decimal import Decimal
from hashlib import sha256
from html import unescape
from pathlib import Path

import notifier
import price_estimator as prices
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r54_searchapi_source_contracts as r54
from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
from tests import test_r56_greater_china_rates_and_domestic_airline_code_contracts as r56
from tests import test_r57_mixed_cabin_date_and_price_safety_contracts as r57
from tests import test_r58_atomic_replace_contention_contracts as r58
from tests import test_r60_notifier_timestamp_daytime_and_zone_contracts as r60


ROOT = Path(__file__).resolve().parents[1]
INVALID = (None, "", 0, -200, True, False, float("nan"), float("inf"), 10**400)
FAMILY = {"adult": 2, "child": 1}
HANDOFFS = {
    "tests/test_r56_greater_china_rates_and_domestic_airline_code_contracts.py": (
        (14717, "01d8470d2548250b4f74a781ce6b70e003e96de370adc4d4c4448f4a35568827"),
        (14246, "6ed028e95cabfca3b6b60d63a7c40b3c3edd95070cc3f4111ed50dd39bde93a8"),
        [(22, "        \"build_display_prices\": \"7d7db146ccf88664e660eeffc9681a90204c485baa1cd827546af1131dfbfc26\",\n"),
         (23, "        \"build_passenger_price_breakdown\": \"278086c8199584dad7b2ab97362d1aed88b383db09e9da2b6a00f77cd061d5cc\",\n"),
         (26, "        \"build_price_tiers\": \"08ce57ea30d23adb432777853a2d5c1dc3dc01570ae17ef8a1816f0cbff969d5\",\n"),
         (27, "        \"calc_transaction_price\": \"00b9d81c2731f6c85e2b6660bca3b022b9c866bed2eee888489d2f32924a08df\",\n"),
         (186, "        self.assertEqual(sum(map(len, scopes.values())), 69)\n")]),
    "tests/test_r57_mixed_cabin_date_and_price_safety_contracts.py": (
        (19114, "a8e60ed2b7099a545558f5926aacc733fcb65293b344e91dc209fb144b120ec5"),
        (18534, "5c1fbd0b93bcb23452d85ebfb979e5eaeaaf3497c6c24fdba63994f4dcfa60d9"),
        [(291, "        files = {**r55.PROTECTED_FILES,\n"),
         (292, "                 \"main.py\": (178961, \"ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3\"),\n"),
         (293, "                 \"domestic_fare_rules.py\": (8262, \"e08504195c70fc3806fe29f6d9aae2505673aaa67e8f446fc9e037a8bbe2539e\"),\n"),
         (294, "                 \"price_estimator.py\": (22967, \"0434bc4e63e594533965edbca3e98bf836b4e7bacdeb429ae7091875bfa4f858\")}\n"),
         (295, "        for path, expected in files.items():\n"),
         (296, "            self.assertEqual(digest((ROOT/path).read_text(encoding=\"utf-8\")), expected, path)\n"),
         (298, "        self.assertEqual(sum(map(len,scopes.values())), 73)\n")]),
    "tests/test_r60_notifier_timestamp_daytime_and_zone_contracts.py": (
        (19686, "fe4e84f540830966b0f6c79b30f5d9cc6f61262473ce52863a25faffc583f8b7"),
        (16745, "75f5458b7157e261e7a9ddc150fa487f842e0252c7dcfbdf59dea6c5140f9a05"),
        [(220, "        restored = {}\n"),
         (221, "        modes = set()\n"),
         (222, "        for path, (before, after, insertions) in HANDOFFS.items():\n"),
         (223, "            src = (ROOT / path).read_text(encoding=\"utf-8\")\n"),
         (224, "            lines = src.splitlines(keepends=True)\n"),
         (225, "            if digest(src) == before:\n"),
         (226, "                modes.add(\"baseline\")\n"),
         (227, "                for index, line in reversed(insertions):\n"),
         (228, "                    self.assertEqual(lines.pop(index), line, path)\n"),
         (229, "                self.assertEqual(digest(\"\".join(lines)), after, path)\n"),
         (230, "                restored[path] = src\n"),
         (231, "            else:\n"),
         (232, "                modes.add(\"candidate\")\n"),
         (233, "                self.assertEqual(digest(src), after, path)\n"),
         (234, "                for index, line in insertions:\n"),
         (235, "                    lines.insert(index, line)\n"),
         (236, "                restored[path] = \"\".join(lines)\n"),
         (237, "                self.assertEqual(digest(restored[path]), before, path)\n"),
         (238, "        self.assertEqual(len(modes), 1)\n"),
         (239, "        path = \"tests/test_r58_atomic_replace_contention_contracts.py\"\n"),
         (240, "        old = restored[path].splitlines(keepends=True)\n"),
         (241, "        old.insert(21, '    \"analyzer.py\": (562144, \"96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949\"),\\n')\n"),
         (242, "        self.assertEqual(digest(\"\".join(old)), (16806, \"73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab\"))\n"),
         (243, "        for transfers in (r57.HANDOFFS, r55.HANDOFFS, r54.HANDOFFS):\n"),
         (244, "            for path, (before, after, insertions) in transfers.items():\n"),
         (245, "                src = restored[path] if path in restored else (ROOT / path).read_text(encoding=\"utf-8\")\n"),
         (246, "                self.assertEqual(digest(src), after, path)\n"),
         (247, "                lines = src.splitlines(keepends=True)\n"),
         (248, "                for index, line in insertions:\n"),
         (249, "                    lines.insert(index, line)\n"),
         (250, "                restored[path] = \"\".join(lines)\n"),
         (251, "                self.assertEqual(digest(restored[path]), before, path)\n"),
         (252, "        old_cache = '    \"request_cache.py\": (52429, \"806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea\"),\\n'\n"),
         (253, "        old_r51 = '    \"tests/test_r51_cross_midnight_window_contracts.py\": (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\"),\\n'\n"),
         (254, "        for path, insertions, expected in (\n"),
         (255, "                (\"tests/test_r51_cross_midnight_window_contracts.py\", [(38, old_cache)],\n"),
         (256, "                 (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\")),\n"),
         (257, "                (\"tests/test_r52_unverified_layover_comfort_contracts.py\", [(26, old_r51), (38, old_cache)],\n"),
         (258, "                 (19185, \"caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f\"))):\n"),
         (259, "            lines = restored[path].splitlines(keepends=True)\n"),
         (260, "            for index, line in insertions:\n"),
         (261, "                lines.insert(index, line)\n"),
         (262, "            self.assertEqual(digest(\"\".join(lines)), expected, path)\n"),
         (263, "\n"),
         (265, "        protected = set(r55.PROTECTED_FILES) | {\"main.py\", \"domestic_fare_rules.py\", \"price_estimator.py\"}\n"),
         (266, "        self.assertEqual(len(protected - {\"notifier.py\"}), 26)\n")]),
}
NOTIFIER_SCOPES = {
    "_collected_datetime": "8235991c9e49725d09316ead36531767b153e03bb0bb5bf0d443a1cfb1de4f32",
    "_collected_time_text": "f1878902bc91e7db22f147ec1eed56f5d1a1da20df0a49103d590b7ebd20c5e4",
    "_flight_price_text": "50fe13b9098b059e1fb9be1339db5960cd7167cfc74a827142a48bfe7676f6d8",
    "_message_collected_time": "893f2892334b4dce92dec5b1ad7470be5b5ba2d90c2136b271c25d221f90b0f9",
    "_flight_is_daytime_enough": "eabd426ba8b0f0641d069d76d13cb28711cd8a118d64edf369914a95a8db54e6",
    "_action_zone_label": "77c25445153ddf08491f8faaa891be65d79290eaeaa78a010ad056bb35ae53a8",
    "_payload_action_range": "2f7bd55acac47b4d307d40fe8321bd666ae3d5d31a63bb6a54a0e61e3c5d4dc4",
}


def digest(text):
    raw = text.encode("utf-8")
    return len(raw), sha256(raw).hexdigest()


class TestTrack1Checkout(unittest.TestCase):
    def test_g01_calc_transaction_price_rejects_missing_nonpositive_bool_and_nonfinite_prices_with_low_confidence(self):
        missing = {"display_price": None, "transaction_price": None, "estimated_price": None,
                   "extra_total": 0, "extra_cost": 0, "extra_items": [], "adjustments": [],
                   "price_range": [None, None], "price_excludes": ["基础票价缺失，暂无法估算实付价"],
                   "confidence": "low", "tax_included": True}
        for name, lcc in (("春秋航空", True), ("MU", False)):
            for price in INVALID:
                flight = {"price": price, "airline": name}
                result = prices.calc_transaction_price(flight, {"baggage": "required"})
                self.assertEqual({k: result.get(k) for k in missing}, missing)
                self.assertIs(result["is_lcc"], lcc)
                self.assertTrue(result["price_includes"])
                self.assertEqual(result, prices.estimate_real_price(flight, None))
        for malformed in (None, False, "not a flight", {}):
            self.assertEqual(prices.calc_transaction_price(malformed, "invalid")["price_range"], [None, None])
        for v in (True, False, 10**400, float("nan"), float("inf")):
            self.assertIsNone(prices.round_display_price(v))

    def test_g02_has_confirmed_checked_bag_requires_explicit_free_evidence_across_all_schemas(self):
        def records(flag, quantity):
            included = {} if flag is None else {"included": flag}
            free = {} if flag is None else {"is_free": flag}
            return ({"fare_rules": {"baggage": {key: quantity, **included}}} for key in ("checked_pieces", "checked_kg")), (
                {"extra": {"baggage_detail": {"checked": {"quantity": quantity, **free}}}},
                {"extra": {"baggage": [{"type": "checked", "quantity": quantity, **free}]}})

        for flag, qty, expected in ((False, 1, False), (None, 20, False), (1, 1, False),
                                    (True, 1, True), (True, 0, False), (True, True, False),
                                    (True, float("inf"), False)):
            fares, extras = records(flag, qty)
            for schema in (*fares, *extras):
                flight = {"airline": "9C", "price": 800, **schema}
                self.assertIs(prices._has_confirmed_checked_bag(flight), expected)
                for requirement in ("required", "unknown"):
                    result = prices.calc_transaction_price(flight, {"baggage": requirement})
                    self.assertEqual(result["extra_total"], 50 if expected else 330)
                    self.assertEqual([i["amount"] for i in result["extra_items"]], [50] if expected else [280, 50])
        self.assertFalse(prices._has_confirmed_checked_bag(None))

    def test_g03_valid_lcc_ota_and_interline_quotes_preserve_exact_checkout_adjustments_and_bool_stops_safety(self):
        f = {"price": 1000, "airlines": ["9C", "MU"], "source": "小代理"}
        for stops, fees in ((True, [280, 50, 80]), (1, [280, 50, 80, 200]), (0, [280, 50, 80])):
            r = prices.calc_transaction_price({**f, "stops": stops}, {})
            self.assertEqual([x["amount"] for x in r["extra_items"]], fees)
            total = 1000 + sum(fees)
            self.assertEqual(r["transaction_price"], total)
            self.assertEqual(r["price_range"], [980, int(total * 1.05)])
            self.assertEqual(r["confidence"], "medium")
        normal = prices.calc_transaction_price({"price": 1000, "airline": "MU"}, {})
        self.assertEqual((normal["extra_total"], normal["confidence"]), (0, "high"))


class TestTrack2Scopes(unittest.TestCase):
    def test_g04_build_display_prices_returns_none_totals_when_required_leg_is_missing_zero_bool_or_nonfinite(self):
        for out, ret in ((None, None), (None, 1200), *((v, None) for v in INVALID),
                         *((1200, v) for v in INVALID if v is not None)):
            tree = prices.build_display_prices(out, ret, FAMILY)
            self.assertEqual([tree[k] for k in ("total", "raw_total", "per_person_blended")], [None]*3)
        for value in INVALID:
            with self.assertRaisesRegex(ValueError, "经济舱outbound缺少单价"):
                prices.build_display_prices(None, passengers={"adult": 2},
                    per_cabin_unit_prices={"outbound": {"economy": value, "business": 4500}},
                    cabin_allocation={"business": {"adult": 1}, "economy": {"adult": 1}})
        self.assertEqual(prices.build_display_prices(1000, 1200, FAMILY, "domestic")["total"], 5500)

    def test_g05_breakdown_and_passenger_totals_return_none_instead_of_zero_for_invalid_unit_prices(self):
        for value in INVALID:
            d = prices.build_passenger_price_breakdown(value, FAMILY, "business", "international")
            self.assertEqual((d["unit_price"], d["total"], d["parts"]), (None, None, []))
            self.assertEqual((d["passengers"]["child"], d["cabin"], d["route_type"], d["factor"]),
                             (1, "business", "international", 2.75))
            self.assertTrue(d["note"] and d["passenger_label"])
            self.assertIsNone(prices.calc_total_price_for_passengers(value, FAMILY))
            self.assertIsNone(prices.calc_total_for_passengers(value, FAMILY))
        self.assertEqual(prices.round_display_price(Decimal("12.5")), 13)

    def test_g06_build_price_tiers_never_treats_missing_or_zero_leg_as_zero_yuan_roundtrip_and_ignores_invalid_estimates(self):
        for out, ret in ((None, 1350), (0, 1350), (1410, 0), (1410, -50), (1410, True), (1410, float("inf"))):
            r = prices.build_price_tiers(out, ret, total_estimated=2500)
            self.assertEqual([r[k] for k in ("unit_roundtrip", "total_roundtrip_ref", "total_estimated",
                                              "per_person_estimated")], [None]*4)
        for v in INVALID:
            r = prices.build_price_tiers(1410, 1350, estimated_outbound=v, estimated_return=v, total_estimated=v)
            self.assertEqual((r["unit_roundtrip"], r["total_estimated"], r["per_person_estimated"]), (2760,)*3)
        self.assertEqual(prices.build_price_tiers(1410, 1350, total_estimated=3000)["total_estimated"], 3000)


class TestTrack3Notifications(baggage.ContractBase):
    def test_g07_notifier_estimated_price_helper_and_summary_lines_ignore_unpriced_flight_estimates(self):
        for price in (None, 0):
            f = {"price": price, "airline": "春秋航空"}
            f["price_estimate"] = prices.calc_transaction_price(f, {"baggage": "required"})
            self.assertIsNone(notifier._estimated_price_value(f))
            self.assertEqual(notifier._price_estimate_summary_lines(f), [])
            for out, ret in ((f, {"price": 1200}), ({"price": 1200}, f)):
                self.assertIsNone(notifier._combo_transaction_total({"outbound": out, "return": ret}))

    def test_g08_end_to_end_notification_payload_and_three_renderers_keep_valid_and_empty_states_consistent(self):
        route = {"origin": "PVG", "destination": "KIX", "depart_date": "2026-12-01", "route_type": "international"}
        subscription = {"preferences": {"passengers": FAMILY}, "passenger_count": 3}
        for flights in ([], [baggage.flight(1000)]):
            payload = notifier.build_notification_payload({"all_flights": flights}, route_info=route,
                                                          subscription=subscription, price_history=[])
            pricing = payload["passenger_pricing"]
            if not flights:
                self.assertIsNone(pricing["unit_price"])
                self.assertIsNone(pricing["total"])
                self.assertEqual(pricing["parts"], [])
            else:
                self.assertEqual(pricing["scope"], "oneway")
                self.assertEqual(pricing["total_price"], 2750)
                self.assertEqual(pricing["main"]["total"], 2750)
                self.assertEqual(len(pricing["main"]["parts"]), 2)
                self.assertEqual(payload["recommended_plans"][0]["price"], 2750)
            self.assertEqual(bool(payload["recommended_plans"]), bool(flights))
            for body in (notifier.render_email(payload)[1],
                         notifier.prepare_push_render(notifier.render_pushplus_sections(payload)).content,
                         notifier.render_detail_html(payload)):
                visible = unescape(re.sub(r"<[^>]+>", " ",body))
                self.assertTrue(visible.strip())
                self.assertNotRegex(visible, r"[¥￥]\s*0(?![\d.])|(?<![A-Za-z])(?:None|nan|inf)(?![A-Za-z])")
                if flights:
                    self.assertIn("2,750", visible)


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
        for path, (before, after, insertions) in r60.HANDOFFS.items():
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
        r60.TestTrack4Guards(self._testMethodName).debug()
        files = {**r55.PROTECTED_FILES,
                 "main.py": (178961, "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3"),
                 "domestic_fare_rules.py": (8262, "e08504195c70fc3806fe29f6d9aae2505673aaa67e8f446fc9e037a8bbe2539e"),
                 "notifier.py": (665266, "b3d1c0d57dd9a86dbdbcc05736b486b474db15bc7ef18a6c74b7bb1c302c4bbe")}
        self.assertEqual(len(files), 26)
        files.update(r58.EXTRA)
        files["atomic_json_store.py"] = (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71")
        files["analyzer.py"] = (564788, "24234da77aafe5cf35dddb3eed78439248acb948a7f40c5f3b2ea9f6450e2ced")
        self.assertEqual(len(files), 29)
        for path, expected in files.items():
            self.assertEqual(digest((ROOT/path).read_text(encoding="utf-8")), expected, path)
        removed = {"build_display_prices", "build_passenger_price_breakdown", "build_price_tiers", "calc_transaction_price"}
        scopes = {**r55.SCOPES, **r56.EXTRA_SCOPES, ("mixed_cabin.py", None): r57.SOURCE_LOCKS}
        remaining = sum(map(len, scopes.values())) - len(set(scopes[("price_estimator.py", None)]) & removed)
        self.assertEqual(remaining, 69)
        self.assertEqual(remaining + len(r58.SOURCE_LOCKS) + 3 + len(r60.EXPECTED_MAIN_CHAIN_SHA256) + 6, 89)
        source = (ROOT/"notifier.py").read_text(encoding="utf-8")
        nodes = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        for name, expected in NOTIFIER_SCOPES.items():
            self.assertEqual(digest(ast.get_source_segment(source, nodes[name]))[1], expected, name)
        source = (ROOT/"price_estimator.py").read_text(encoding="utf-8")
        self.assertEqual(len(source) - len(source.rstrip("\n")), 1)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        r60.TestTrack4Guards(self._testMethodName).debug()


if __name__ == "__main__":
    unittest.main()
