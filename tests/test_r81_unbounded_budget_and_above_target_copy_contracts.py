"""R81: price labels and purchase advice need a real, applicable benchmark."""

import ast
import inspect
import json
import logging
import tempfile
import unittest
from copy import deepcopy
from hashlib import sha256
from itertools import product
from pathlib import Path
from unittest.mock import patch

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import analyzer
import config_loader
import main
import notifier
import plan_tracker
import web_form
from test_legacy_notification_renderer_retirement import EXPECTED_MAIN_CHAIN_SHA256
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
from tests import test_r61_price_estimator_missing_price_and_baggage_contracts as r61
from tests import test_r62_comparable_percentile_domestic_baggage_and_redeye_contracts as r62
from tests import test_r68_display_caliber_alignment_contracts as display
from tests import test_r80_fare_verification_and_scenario_baggage_contracts as r80
from tests import test_return_phase_processing as returns
from werkzeug.datastructures import MultiDict

ROOT = Path(__file__).resolve().parents[1]
PROTECTED = r80.PROTECTED
INVALID = (None, "", 0, -100, True, False, float("nan"), float("inf"))


def combo_tags(total, **limits):
    combo = {"outbound": returns.flight(True), "return": returns.flight(False), "total_price": total}
    return notifier._round_trip_combo_tags(combo, {"route_type": "international", **limits}, None)


def quote(price, outbound=True):
    flight = returns.flight(outbound, price)
    day = "2026-09-02" if outbound else "2026-09-07"
    flight.update(route_type="international", departure_date=day, collected_at="2026-09-01T09:00:00+00:00",
                  data_source="juhe+serpapi", fare_rules=display.included_rules(), applicable_to_current_quote=True)
    flight["segments"][0].update(dep_time=day + " 13:00", arr_time=day + " 15:30")
    return flight


def notification(total, target, maximum, round_trip):
    prefs = dict(route_type="international", passengers={"adult": 1}, budget_strategy="explicit",
                 target_price=target, max_budget=maximum, budget_scope="per_person")
    route = dict(prefs, origin="PVG", destination="KIX", depart_date="2026-09-02", round_trip=round_trip)
    subscription = {"basic": {"route_type": "international"}, "constraints": prefs,
                    "preferences": {"passengers": prefs["passengers"]}}
    outbound = analyzer.analyze_all_flights(
        [quote(total // 2 if round_trip else total)], hard_constraints=prefs,
        low_price_trip_type="round_trip" if round_trip else "one_way")
    outbound["days_to_dept"] = 1
    if round_trip:
        route["return_date"] = "2026-09-07"
        inbound = analyzer.analyze_all_flights([quote(total // 2, False)], hard_constraints=prefs,
                                               low_price_trip_type="round_trip")
        outbound["round_trip_analysis"] = analyzer.analyze_round_trip(
            outbound, inbound, target_price=target, max_budget=maximum, emit_diagnostics=False)
    return notifier.build_notification_payload(outbound, route_info=route, subscription=subscription, price_history=[])


class BudgetBenchmarkContracts(baggage.ContractBase):
    def setUp(self):
        # ContractBase fixes both clocks, isolates storage and stubs push history and tracking.
        super().setUp()
        for module in (analyzer, notifier):
            self.enterContext(patch.object(module, "shanghai_today", return_value=baggage.FixedDatetime.now().date()))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", self.root / "plans"))
        for name in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL", "httpx.post"):
            self.enterContext(patch(name, side_effect=AssertionError("R81 must remain offline")))

    def assert_pending(self, tags):
        self.assertEqual(tags.split("|")[0].strip(), "价格待判断")
        self.assertNotRegex(tags, "价格偏高|超预算")

    def test_g01_unbounded_or_invalid_benchmarks_emit_pending_price_tag_never_high_or_over_budget(self):
        self.assert_pending(combo_tags(2400))
        for target, maximum in product(INVALID, repeat=2):
            self.assert_pending(combo_tags(2400, target_price=target, max_budget=maximum))
            self.assert_pending(combo_tags(2400, target_price=target, budget=maximum))
        for invalid in INVALID:
            self.assert_pending(combo_tags(invalid, target_price=2000, max_budget=3000))
            route = {"route_type": "international", "target_price": invalid}
            for flight in (quote(2400), dict(quote(2400), target_compare_price=2400)):
                price, target = notifier._single_leg_comparison(flight, route)
                self.assertIsNone(target, invalid)
                self.assertEqual(price, 2400)
                self.assert_pending(notifier._flight_status_tags(flight, route))

    def test_g02_evaluate_purchase_budget_and_combo_tags_distinguish_above_target_from_over_budget_and_unbounded(self):
        for price in INVALID:
            decision = analyzer.evaluate_purchase_budget(price, 2000, 3000)
            self.assertEqual(decision["status"], "no_price", price)
            self.assertIsNone(decision["price"])
            self.assertIs(decision["is_over_budget"], False)
        for target, maximum in product(INVALID, repeat=2):
            decision = analyzer.evaluate_purchase_budget(2400, target, maximum)
            self.assertEqual(decision["status"], "unbounded", (target, maximum))
            self.assertIsNone(decision["target_price"])
            self.assertIsNone(decision["max_budget"])
            self.assertIs(decision["is_over_budget"], False)
        self.assertEqual(analyzer.evaluate_purchase_budget(1900, 2000, 1500)["status"], "over_budget")
        for maximum in INVALID:
            for total, expected in ((1900, "价格偏低"), (2080, "接近理想"), (2400, "价格中等"), (2700, "高于理想")):
                tags = combo_tags(total, target_price=2000, max_budget=maximum)
                self.assertEqual(tags.split("|")[0].strip(), expected, (total, maximum))
                self.assertNotRegex(tags, "超预算|价格偏高")
        for maximum, expected in ((2600, "超预算"), (2800, "预算内")):
            tags = combo_tags(2700, target_price=2000, max_budget=maximum)
            self.assertEqual(tags.split("|")[0].strip(), expected)

    def test_g03_decision_summary_and_roundtrip_budget_advice_never_claim_above_ideal_without_target(self):
        advice = analyzer._roundtrip_budget_advice
        for target in INVALID:
            decision = analyzer.generate_decision_summary(2400, target, 3000)
            self.assertEqual(decision["price_judgment"], "在预算内", target)
            self.assertEqual(decision["conclusion"], "可以观察")
            self.assertNotIn("理想", "".join(decision["reasons"]))
            self.assertEqual(advice(2400, target, 3000, budget_is_roundtrip=True),
                             "往返总价在预算内，可结合出行需求继续观察")
        decision = analyzer.generate_decision_summary(2400, 2000, 3000)
        self.assertEqual(decision["price_judgment"], "在预算内但高于理想价")
        self.assertEqual(decision["conclusion"], "可以观察")
        self.assertEqual(analyzer.generate_decision_summary(2400, None, None)["price_judgment"],
                         "需要结合历史价格判断")
        self.assertEqual(advice(2400, 2000, 3000, True), "往返总价在预算内但高于理想价，可继续观望")
        self.assertEqual(advice(1900, 2000, 1500, True), "往返总价超出预算，建议等待降价")
        for maximum in INVALID:
            self.assertEqual(advice(2080, 2000, maximum, True), "往返总价接近理想价，可核实支付页后决定")
            above = advice(2600, 2000, maximum, True)
            self.assertEqual(above, analyzer.ABOVE_TARGET_EXECUTION_COPY)
            self.assertNotIn("超出预算", above)
            for target in INVALID:
                self.assertEqual(advice(2400, target, maximum, True), "")
        for total in INVALID:
            self.assertEqual(advice(total, 2000, 3000, True), "")

    def test_g04_execution_advice_and_price_policy_never_fabricate_user_setting_or_ideal_when_unbounded(self):
        advice = analyzer.build_execution_advice
        policy = notifier._payload_price_policy_decision
        for target, maximum in product(INVALID, repeat=2):
            risk = advice(2400, 2400, 2520, target, maximum, "涨价风险")
            for key in ("label", "conclusion", "summary", "condition"):
                self.assertNotRegex(risk[key], "理想价|理想入手价|（你的设置）|价格偏高|超预算|可以购买前验证")
            self.assertEqual(risk["summary"], "未设置预算基准，暂不判断价格高低，仅提示涨价风险")
            self.assertIn("涨价风险", risk["conclusion"])
            for result in (advice(99999, 99999, 104999, target, maximum, None),
                           advice(99999, 99999, 104999, target, maximum, "同日更优方案"),
                           policy(99999, 99999, 104999, target, maximum)):
                self.assertEqual(result["conclusion"], "可以观察")
                self.assertNotRegex(json.dumps(result, ensure_ascii=False), "可以购买前验证|可验证购买|（你的设置）")
        for target in INVALID:
            risk = advice(2400, 2400, 2520, target, 3000, "涨价风险")
            self.assertIn("最高预算内", risk["conclusion"])
            self.assertIn("涨价风险", risk["conclusion"])
            self.assertNotRegex("".join(risk.values()), "高于你的理想价|高于理想入手价")
        self.assertEqual(advice(2400, 2400, 2520, 2000, 3000, "涨价风险")["conclusion"],
                         "价格已高于你的理想价且在上涨，建议继续观察，暂不建议买入")
        self.assertEqual(advice(2400, 2400, 2520, 2500, None, "涨价风险")["conclusion"],
                         "价格仍可接受，但呈上涨趋势，可验证后决定")
        for target, maximum in ((7800, None), (None, 3000)):
            for payment, label, conclusion in ((2400, "可验证购买", "可以购买前验证"),
                                               (2600, "验证后再买", "值得验证，不建议直接下单")):
                result = advice(2400, payment, 2520, target, maximum)
                self.assertEqual((result["label"], result["conclusion"]), (label, conclusion))
                self.assertEqual(policy(2400, payment, 2520, target, maximum)["conclusion"], conclusion)

    def test_g05_budget_gap_and_next_step_guidance_ignore_nonpositive_or_nonfinite_benchmarks(self):
        for maximum, ideal in product(INVALID, repeat=2):
            gap = analyzer.build_budget_gap(2400, maximum, ideal)
            self.assertIsNone(gap["over_max"])
            self.assertIsNone(gap["over_ideal"])
            self.assertEqual(gap["items"], [])
            self.assertEqual(gap["text"], "")
            self.assertIs(gap["is_over_budget"], False)
            guide = analyzer.build_next_step_guidance("涨价风险", 2400, maximum, ideal)
            self.assertNotRegex(json.dumps(guide["items"], ensure_ascii=False), "跌破¥0|跌破¥-|当前日期偏贵")
            self.assertIn("未设预算基准,可补充理想价/最高预算或对比临近日期价格",
                          [item["summary"] for item in guide["items"]])
        for maximum, ideal, watch in ((2300, None, "跌破¥2,300"), (None, 2000, "跌破¥2,000")):
            items = analyzer.build_next_step_guidance("涨价风险", 2400, maximum, ideal)["items"]
            self.assertIn("当前日期偏贵,换日期可能更便宜", [item["summary"] for item in items])
            self.assertIn(watch, items[0]["summary"])

    def test_g06_end_to_end_payload_and_three_surfaces_stay_honest_across_unbounded_max_only_and_target_only(self):
        unbounded = ("价格偏高", "高于你的理想价", "高于理想入手价", "在预算内但高于理想价",
                     "可以购买前验证", "可验证购买", "超预算", "超出最高预算")
        max_only = ("高于理想", "高于你的理想价", "高于理想入手价", "在预算内但高于理想价",
                    "超出最高预算", "已超过你的最高可接受价", "不满足购买条件")
        target_only = ("超预算", "超出最高预算", "不满足购买条件", "价格偏高")
        for total, target, maximum, round_trip, tag, forbidden in (
            (2400, None, None, True, "价格待判断", unbounded),
            (2400, None, None, False, "价格待判断", unbounded),
            (2400, None, 3000, True, "预算内", max_only),
            (2700, 2000, None, True, "高于理想", target_only),
        ):
            payload = notification(total, target, maximum, round_trip)
            self.assertTrue(payload["recommended_plans"])
            plan = payload["recommended_plans"][0]
            self.assertEqual(payload["display_price"], total)
            if target is None and maximum is None:
                self.assertEqual((payload["days_to_dept"], payload["push_type"]), (1, "涨价风险"))
            if target is not None:
                self.assertEqual(payload["recommendation"], analyzer.ABOVE_TARGET_EXECUTION_COPY)
            if maximum is not None and target is None:
                self.assertNotIn("超预算", notifier._tag_parts(plan["tags"]))
                self.assertEqual(payload["purchase_budget_decision"]["status"], "within_budget")
                self.assertIs(payload["purchase_budget_decision"]["is_over_budget"], False)
                self.assertIs(payload["budget_gap"]["is_over_budget"], False)
            texts = {"payload": json.dumps(payload, ensure_ascii=False, default=str)}
            for channel, raw in display.surfaces(payload).items():
                texts[channel] = display.visible(raw)
                self.assertTrue(texts[channel], channel)
                if target is not None:
                    self.assertIn(analyzer.ABOVE_TARGET_EXECUTION_COPY, texts[channel], channel)
            self.assertIn(tag, notifier._tag_parts(plan["tags"]))
            for channel, text in texts.items():
                for word in forbidden:
                    self.assertNotIn(word, text, (channel, target, maximum, round_trip))


class PriceCopyGuards(unittest.TestCase):
    def test_g07_untouched_protected_modules_ast_locks_and_trailing_newlines_hold(self):
        self.assertEqual(len(PROTECTED), 22)
        for rel, expected in PROTECTED.items():
            self.assertFalse(Path(rel).name.startswith("test_r"), rel)
            self.assertEqual(r80.digest((ROOT / rel).read_bytes().replace(b"\r\n", b"\n")), expected, rel)
        for rel, count in (("analyzer.py", 7), ("notifier.py", 18), ("main.py", 1)):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, rel)
        for rel, groups in (
            ("notifier.py", ((EXPECTED_MAIN_CHAIN_SHA256, 4), (r61.NOTIFIER_SCOPES, 7))),
            ("analyzer.py", ((r80.ANALYZER_LOCKS, 5), (r55.SCOPES[("analyzer.py", None)], 21),
                             (r62.SCOPE_HASHES["analyzer.py"], 6))),
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            nodes = {node.name: node for node in ast.parse(text).body if isinstance(node, ast.FunctionDef)}
            for locks, count in groups:
                self.assertEqual(len(locks), count, rel)
                for name, expected in locks.items():
                    segment = ast.get_source_segment(text, nodes[name])
                    self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), expected, name)
        self.assertEqual(len(r55.INSPECT), 2)
        for name, expected in r55.INSPECT.items():
            source = inspect.getsource(getattr(analyzer, name))
            self.assertEqual(sha256(source.encode("utf-8")).hexdigest(), expected, name)

    def test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root / "runtime.yaml"))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", root / "plans"))
        fixtures = ROOT / "tests/fixtures"
        payload = json.loads((fixtures / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        expected = {
            "email": (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            "pushplus": (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            "detail": (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        }
        email = notifier.render_email(deepcopy(payload))[1]
        push = notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content
        detail = notifier.render_detail_html(deepcopy(payload))
        for name, text in (("email", email), ("pushplus", push), ("detail", detail)):
            self.assertEqual(r80.digest(text.encode("utf-8")), expected[name], name)

        baseline = json.loads((fixtures / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(baseline["scenarios"]), 11)
        for name, case in baseline["scenarios"].items():
            for page in ("quick", "full"):
                form = MultiDict((key, str(item)) for key, value in case["form_input"].items()
                                 for item in (value if isinstance(value, list) else [value]))
                form["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        result = unittest.TestResult()
        unittest.TestSuite([returns.ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
