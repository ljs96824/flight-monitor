"""R59: compare like fares, and distinguish a price goal from a spending cap."""
import ast
from hashlib import sha256
import json
from pathlib import Path
import unittest

import analyzer
import notifier
from tests import test_baggage_eligibility_and_budget_caliber as baggage


ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-10-01"
NEXT = "2026-10-02"
CONFLICT = "来源价格矛盾"


def checked(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except Exception as exc:
        raise AssertionError(f"{function.__name__} raised {type(exc).__name__}: {exc}") from exc


def quote(price, source="juhe", cabin="economy", day=DAY, **extra):
    return dict(flight_combo="MU225", price=price, data_source=source, cabin_class=cabin,
                departure_date=day, **extra)


def anomalies(rows, kind=None, history=None):
    result = checked(analyzer.detect_price_anomalies, rows, history)
    return [a for a in result if kind is None or a["type"] == kind]


class TestTrack1CrossCabinAndDateAnomalyIsolation(unittest.TestCase):
    def test_g01_cross_cabin_same_flight_combo_never_triggers_false_source_price_contradiction(self):
        for economy, business in (("economy", "business"), ("经济舱", "商务舱")):
            self.assertEqual(anomalies([quote(2200, cabin=economy), quote(5683, "serpapi", business)], CONFLICT), [])
        entries = [{"source": "juhe", "price": 2200},
                   {"source": "serpapi", "price": 5683, "cabin": "公务舱"}]
        self.assertEqual(anomalies([quote(2200, source_price_details=entries)], CONFLICT), [])
        rows = [quote(2000), quote(2600, "serpapi", "经济舱"),
                quote(5000, "serpapi", "business"), quote(6500, "searchapi", "商务舱")]
        results = anomalies(rows, CONFLICT)
        self.assertEqual(len(results), 2)
        self.assertEqual({(a["cabin_class"], a["departure_date"], a["min_price"], a["max_price"])
                          for a in results}, {("economy", DAY, 2000, 2600), ("business", DAY, 5000, 6500)})
        self.assertEqual(anomalies([quote(2000), quote(2400, "serpapi")], CONFLICT), [])

    def test_g02_cross_date_same_flight_and_mixed_cabin_statistical_zscore_are_isolated(self):
        later = quote(1800, "serpapi", day="", segments=[{"dep_time": NEXT+"T08:00:00"}])
        self.assertEqual(anomalies([quote(3000), later], CONFLICT), [])
        rows = [quote(p) for p in (1950, 1970, 1980, 2000, 2000, 2020, 2030, 2050)]
        rows += [quote(p, cabin="business") for p in (5900, 6100)]
        self.assertFalse([a for a in anomalies(rows) if a["type"].startswith("统计")])
        paired = [quote(p, s, day=d) for d in (DAY, NEXT) for p, s in ((2000, "juhe"), (2600, "serpapi"))]
        self.assertEqual([a["departure_date"] for a in anomalies(paired, CONFLICT)], [DAY, NEXT])
        rows = [quote(1000) for _ in range(8)] + [quote(3000)]
        self.assertEqual([a["cabin_class"] for a in anomalies(rows, "统计高价异常")], ["economy"])

    def test_g03_history_by_flight_none_unlabeled_cabin_history_and_nonfinite_prices_stay_safe(self):
        history = {"by_flight": None, "records": [{"flight_combo": "MU225", "price": 1800}]}
        self.assertEqual(len(anomalies([quote(1400)], "疑似bug票价", history)), 1)
        self.assertEqual(anomalies([quote(1400, cabin="business")], "疑似bug票价", history), [])
        history["records"][0]["cabin"] = "商务舱"
        self.assertEqual(anomalies([quote(1400)], "疑似bug票价", history), [])
        self.assertEqual(len(anomalies([quote(1400, cabin="business")], "疑似bug票价", history)), 1)
        bad = [None, True, 0, -1, float("nan"), float("inf"), 10**400]
        self.assertEqual(anomalies([None, False, "bad", *[quote(p) for p in bad],
                                    quote(1800, previous_price=float("inf"))]), [])


class TestTrack2UnboundedBudgetAndMaxBudgetPrecedence(unittest.TestCase):
    def test_g04_unbounded_max_budget_above_tolerance_returns_above_target_never_over_budget(self):
        for cap in (None, 0, -100, float("nan"), float("inf"), True):
            advice = checked(analyzer.price_tolerance_advice, 1350, 1000, 100, cap)
            self.assertEqual((advice["level"], advice["label"]), ("above_target", "高于理想浮动区间，建议观望"))
            self.assertIsNone(advice["max_budget"])
            budget = checked(analyzer.evaluate_purchase_budget, 1350, 1000, cap)
            self.assertIsNone(budget["max_budget"])
            self.assertEqual((budget["status"], budget["is_over_budget"]), ("above_target", False))
        for tol, expected in ((None, 100), (True, 100), (float("nan"), 100), (float("inf"), 100), (-1, 0)):
            self.assertEqual(checked(analyzer.price_tolerance_advice, 1300, 1000, tol)["tolerance"], expected)
        self.assertIsNone(checked(analyzer.price_tolerance_advice, 1350, None, 0, 1300))

    def test_g05_explicit_max_budget_precedence_wins_when_max_budget_below_target_or_buy_upper(self):
        for price, target, tol, cap in ((1900, 2000, 100, 1500), (1250, 1000, 300, 1200)):
            self.assertEqual(checked(analyzer.price_tolerance_advice, price, target, tol, cap)["level"], "over_budget")
            summary = checked(analyzer.generate_decision_summary, price, target, cap, execution_grade="A")
            self.assertEqual(summary["price_judgment"], "超出预算")
            self.assertNotEqual(summary["conclusion"], "强烈建议购买")
            self.assertEqual(checked(analyzer.evaluate_purchase_budget, price, target, cap)["status"], "over_budget")
        self.assertEqual(checked(analyzer.price_tolerance_advice, 1100, 1000, 100, 1100)["level"], "within_tolerance")

    def test_g06_execution_grade_gives_b_or_c_for_above_target_without_max_budget_and_d_only_when_truly_over_budget(self):
        for risk, fare, cap, expected in (("low", "match", None, "B"), ("high", "match", None, "C"),
                                           ("medium", "mismatch", None, "C"), ("low", "match", 1300, "D")):
            flight = quote(1350, execution_risk={"level": risk}, transfer_risk={"level": "low"},
                           fare_verification={"level": fare},
                           price_advice=checked(analyzer.price_tolerance_advice, 1350, 1000, 100, cap))
            self.assertEqual(checked(analyzer.calc_execution_grade, flight)["grade"], expected)
        flight.update(transfer_risk={"level": "high"}, price_advice={"level": "above_target"})
        self.assertEqual(checked(analyzer.calc_execution_grade, flight, {"companions": "with_child"})["grade"], "D")
        for invalid in (True, 0, float("inf")):
            self.assertEqual(checked(analyzer.calc_execution_grade, {**flight, "price": invalid})["grade"], "D")


class TestTrack3AnalyzeAllFlightsAndNotifierEndToEnd(baggage.ContractBase):
    def offer(self, price, cabin="economy"):
        flight = baggage.flight(price, cabin_class=cabin, flight_combo="MU225",
                                departure_date="2099-10-01", collected_at="2026-09-01T09:00:00+00:00",
                                data_source="juhe+serpapi")
        flight["segments"][0].update(flight_no="MU225", dep_time="2099-10-01 13:00", arr_time="2099-10-01 15:30")
        return flight

    def analyze_and_render(self, flights, strategy, mode="balanced"):
        prefs = {"budget_strategy": strategy, "target_price": 1000, "target_price_scope": "per_person_oneway",
                 "price_tolerance": 100, "route_type": "international", "cabin_policy": "business_allowed"}
        result = checked(analyzer.analyze_all_flights, flights, mode=mode, hard_constraints=prefs, low_price_trip_type="one_way")
        self.assertNotIn("error", result)
        payload = checked(notifier.build_notification_payload, result, route_info={**prefs, "origin": "PVG",
                          "destination": "KIX", "depart_date": "2099-10-01"}, price_history=[])
        _, email = checked(notifier.render_email, payload)
        push = checked(notifier.prepare_push_render, checked(notifier.render_pushplus_sections, payload)).content
        detail = checked(notifier.render_detail_html, payload)
        for body in (email, push, detail):
            self.assertTrue(body.strip())
        return result, payload, (email, push, detail)

    def test_g07_analyze_all_flights_low_price_alert_and_target_only_keep_actionable_flights_undropped_by_notifier(self):
        for strategy in ("explicit", "low_price_alert"):
            result, payload, bodies = self.analyze_and_render([self.offer(1350)], strategy)
            flight, = result["all_flights"]
            if strategy == "explicit":
                self.assertIsInstance(result["price_band"], dict)
                self.assertEqual(result["price_band"]["level"], "above_target")
                self.assertEqual(flight["price_advice"]["level"], "above_target")
                self.assertEqual(flight["execution_grade"], "B")
            else:
                self.assertIsNone(result["price_band"])
                self.assertNotIn("price_advice", flight)
                self.assertNotEqual(flight["execution_grade"], "D")
            primary = [p["main_flight"]["flight_combo"] for p in payload["recommended_plans"]]
            self.assertIn("MU225", primary)
            for text in (json.dumps(payload, ensure_ascii=False, default=str), *bodies):
                self.assertNotIn("超出最高预算", text)

    def test_g08_analyze_all_flights_business_allowed_pool_emits_zero_false_cross_cabin_contradictions(self):
        result, _, bodies = self.analyze_and_render([self.offer(2200), self.offer(5683, "business")],
                                                   "explicit", "business_allowed")
        self.assertEqual({f["cabin_class"] for f in result["all_flights"]}, {"economy", "business"})
        self.assertFalse([a for a in result["price_anomalies"] if a["type"] == CONFLICT])
        for body in bodies:
            self.assertIn("MU225", body)


class TestTrack4Guards(unittest.TestCase):
    def test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact(self):
        from tests import test_r58_atomic_replace_contention_contracts as r58
        old = (ROOT / "tests/test_r58_atomic_replace_contention_contracts.py").read_text(encoding="utf-8")
        before = (16806, "73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab")
        after = (16709, "366553588ae2deaa376469f17118208966bc215368f9369d4b6a788aa8170c9c")
        line = '    "analyzer.py": (562144, "96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949"),\n'
        def digest(text):
            b = text.encode("utf-8")
            return len(b), sha256(b).hexdigest()
        lines = old.splitlines(keepends=True)
        if digest(old) == before:
            self.assertEqual(lines.pop(21), line)
            self.assertEqual(digest("".join(lines)), after)
        else:
            self.assertEqual(digest(old), after)
            lines.insert(21, line)
            self.assertEqual(digest("".join(lines)), before)
        r58.TestTrack4Guards("test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact").debug()
        source = (ROOT / "atomic_json_store.py").read_text(encoding="utf-8")
        self.assertEqual(digest(source), (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"))
        locked = {"_replace_with_retry": "c32ca258c2bce7d0f007b7511e57d7c97f11497fe3f9909e15efb5cec03bc5d4",
                  "_write_json_atomic": "7c47e7d7440cb099f425e92279525b7aa61add92aaa8e0e88e4a813ab9c2e21a",
                  "write_text_atomic": "0e530efbb0aaa49fdf14c6ac79764d8ceac018227dfb88b4a825dc4892865fe6"}
        nodes = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        for name, expected in locked.items():
            self.assertEqual(sha256(ast.get_source_segment(source, nodes[name]).encode("utf-8")).hexdigest(), expected)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        from tests import test_r58_atomic_replace_contention_contracts as r58
        r58.TestTrack4Guards("test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()


if __name__ == "__main__":
    unittest.main()
