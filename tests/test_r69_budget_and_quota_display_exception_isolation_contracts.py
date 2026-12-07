"""Budget contradiction and read-only quota failure contracts at delivery boundaries."""
import ast
import builtins
import copy
import hashlib
import io
import json
import re
import tempfile
import unittest
from contextlib import ExitStack, contextmanager, redirect_stdout
from html import unescape
from pathlib import Path
from unittest.mock import Mock, patch

import api_usage
import collection_plan
import config_loader
import main
import notifier
import plan_tracker
import pricing
import request_cache
import storage
from test_legacy_notification_renderer_retirement import EXPECTED_MAIN_CHAIN_SHA256
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r61_price_estimator_missing_price_and_baggage_contracts as r61
from tests import test_r68_display_caliber_alignment_contracts as r68


ROOT = Path(__file__).resolve().parents[1]
FALLBACK = "配额总览:展示不可用(不得据此恢复配额)"
BUDGET_UNAVAILABLE = "预算判断不可用"
FALSE_BUDGET = ("超出预算", "超过预算", "高于预算", "预算不足", "超出最高预算",
                "预算(双向候选池)排除最多", "放宽条件(预算)")
ROUTE = "PVG-KIX"
ROUTE_INFO = {"origin": "PVG", "destination": "KIX", "depart_date": "2099-10-01", "route_type": "international"}
PROTECTED = {
    "main.py": (178961, "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3"),
    "analyzer.py": (574059, "8aadef328e2241eadf843392c0a2db04c006cfeebf18a3c98ad17f75e12e34f0"),
    "api_usage.py": (26348, "07df78a620a07ab957638ff38c9664faf6d853df9a54b5077ef5b4b575933a03"),
    "request_cache.py": (53260, "9be193cf38f23c2ee507d9e9a40a3b0d8a7f782cbcb807662b1f4423d8ece3a3"),
    "collection_plan.py": (40824, "855215c759e4d93145ef0f82dd6d4895faeedc3bd50e3806920c5aa85c897f82"),
    "config_loader.py": (7067, "6c466dd43426947f6cd58e98fa4cfa9b416bf1f025cd77cb87da1e859d23f315"),
    "quota_policy.py": (8899, "ae50bb4bc56079044f94ccc95880e299fd363e6a0db885f8f3d53f6f5bc997aa"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "basket_collect.py": (39889, "ea960f9af597e70450920796fe398f238d161eb0c28071c136f853f158572f06"),
    "email_notifier.py": (11075, "5d08cf2026b01ca9d9f4e2851d558766d3e0b9d3c344fca3421da608d1a3526e"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "test_api_usage_fail_closed.py": (11558, "2a9987584ac634a1de48a12a40dae86edb6ea580bdcbd75e95fc94ccdcd71d60"),
    "tests/test_caliber_guard.py": (1765, "b45bf11534424a48ee75a785fa2dcdae03a93f1a43f6885ff683fbb7f7929231"),
    "tests/test_r68_display_caliber_alignment_contracts.py": (19298, "8a223d012ed807c1d992ada42289278f0c1ab4d2dabd5253077f4fcc4ef3bbf1"),
    "test_legacy_notification_renderer_retirement.py": (5537, "a857e99def8d55d03a4589e4ff018071d67bfbc182b90884be4d0f890323edea"),
}


def price_summary(**changes):
    return {"lowest": 1200, "count": 2, "price_scope": "per_person_roundtrip",
            "max_budget_scope": "per_person_roundtrip", "max_budget": 1700,
            "primary_cause": "budget", "reason": "超出预算", **changes}


def diagnosis():
    counts = {
        "reason": "【预算】候选超出预算",
        "primary_cause": "budget",
        "reason_counts": {"budget": 2},
        "max_bottleneck": {"key": "budget", "label": "预算", "count": 2, "ratio": 100.0},
    }
    return {**counts, "counts": copy.deepcopy(counts), "price_summary": price_summary()}


def no_primary():
    result = diagnosis()
    return {"route": ROUTE, "push_type": "无匹配方案", "recommended_plans": [],
            "no_primary_reason": result["reason"], "no_primary_diagnosis": result,
            "candidate_price_summary": result["price_summary"]}


def normal_analysis():
    flight = baggage.flight(1350, departure_date=ROUTE_INFO["depart_date"])
    flight["segments"][0].update(dep_time="2099-10-01 13:00", arr_time="2099-10-01 15:30")
    return {"all_flights": [flight]}


def visible(text):
    return re.sub(r"\s+", "", unescape(re.sub(r"<[^>]+>", " ", text)))


def runtime_config():
    return {
        "source_quota_budget": {"juhe": {
            "packs": [{"id": "fixture", "added": 200, "added_at": "2026-01-01"}],
            "reconciliation": {"checked_at": "2026-01-01T00:00:00+08:00", "console_remaining": 200},
            "reserve": {"epoch_started_at": "2026-01-01T00:00:00+08:00", "target_date": "2099-01-01"},
        }},
        "RESEARCH_BASKET_ENABLED": False,
        "RESEARCH_BASKET_STRATEGY": "legacy",
        "paused_research_routes": [],
        "subscriptions": [],
    }


class BudgetAndQuotaDisplayIsolationContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ledger = self.root / "api_usage.json"
        self.runtime = self.root / "runtime.yaml"
        for module, name, path in (
            (api_usage, "DEFAULT_USAGE_PATH", self.ledger),
            (config_loader, "RUNTIME_CONFIG_PATH", self.runtime),
            (main, "API_USAGE_PATH", self.ledger),
            (main, "RUNTIME_SETTINGS_PATH", self.runtime),
            (storage, "DB_PATH", self.root / "prices.db"),
            (plan_tracker, "DEFAULT_DATA_DIR", self.root / "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", self.root / "feedback.json"),
            (notifier, "NOTIFICATIONS_LOG", self.root / "notifications.txt"),
        ):
            self.enterContext(patch.object(module, name, path))
        self.enterContext(patch.dict("os.environ", {"NO_LIVE_API": "1", "SHARED_DETAIL_ACCESS_TOKEN": ""}))
        for target in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError("offline boundary")))
        self.enterContext(patch.object(notifier.httpx, "post", create=True, side_effect=AssertionError("offline boundary")))

    @contextmanager
    def quota_fault(self, stage, failure):
        import_original = builtins.__import__

        def import_fault(name, globals=None, locals=None, fromlist=(), level=0):
            if level == 0 and name == "api_usage" and fromlist and "format_quota_overview" in fromlist:
                raise failure
            return import_original(name, globals, locals, fromlist, level)

        with ExitStack() as stack:
            for mod, member, phase, result in (
                (collection_plan, "load_collection_settings", "settings", {"source_quota_budget": {}}),
                (api_usage, "load_usage_strict", "ledger", {"version": 2, "dates": {}, "entries": []}),
                (api_usage, "format_quota_overview", "format", "quota fixture"),
            ):
                stack.enter_context(patch.object(mod, member, return_value=result,
                                                 side_effect=failure if stage == phase else None))
            if stage == "import":
                stack.enter_context(patch.object(builtins, "__import__", side_effect=import_fault))
            yield

    def must_complete(self, func, *args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            self.fail(f"{func.__name__} escaped {type(exc).__name__}: {exc}")

    def assert_budget_degraded(self, body):
        self.assertIn(BUDGET_UNAVAILABLE, body)
        for false_text in FALSE_BUDGET:
            self.assertNotIn(false_text, visible(body))

    def deliver(self, method, analysis):
        sub = {"id": "r69-offline", "notification_goals": {"method": method, "email": "r69@example.invalid"}}
        output = io.StringIO()
        with (redirect_stdout(output),
              patch.object(main, "send_email", return_value=True) as email,
              patch.object(main, "send", return_value=True) as push,
              patch.object(main, "_save_result_for_page", return_value={"target_reached": True}) as page):
            sent = main._deliver_notification(sub, ROUTE, {"analysis_result": analysis, "route_info": ROUTE_INFO})
        log = output.getvalue()
        self.assertTrue(sent, log)
        self.assertNotIn('"aborted"', log)
        page.assert_called_once()
        self.assertEqual(email.call_count, int(method in ("email", "both")))
        self.assertEqual(push.call_count, int(method in ("pushplus", "both")))
        prefix = "[推送渠道] "
        records = [json.loads(line[len(prefix):]) for line in log.splitlines() if line.startswith(prefix)]
        if method != "page_only":
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertIs(record["any_sent"], True)
            self.assertEqual(record["method"], method)
            self.assertIs(record["email_sent"], True if method in ("email", "both") else None)
            self.assertIs(record["pushplus_sent"], True if method in ("pushplus", "both") else None)
            self.assertNotIn("aborted", record)
        else:
            self.assertNotIn(prefix, log)
        email_body = email.call_args.args[2] if email.called else ""
        push_body = notifier.prepare_push_render(push.call_args.args[0]).content if push.called else ""
        return email_body, page.call_args.args[1], push_body

    def test_g01_low_level_budget_invariant_raises_while_summary_text_degrades_without_false_claims(self):
        check = getattr(notifier, "assert_candidate_budget_summary_consistent", None)
        self.assertTrue(callable(check), "low-level invariant must remain directly testable")
        candidates = [
            price_summary(), price_summary(reason="????"), price_summary(reason="【预算】过滤"),
            price_summary(lowest=1700), price_summary(count="invalid"),
            price_summary(price_scope="per_person_oneway", max_budget_scope="all_passengers_roundtrip"),
            price_summary(max_budget_scope="all_passengers_roundtrip"),
            price_summary(price_scope="unknown_scope"), price_summary(max_budget_scope="unknown_scope"),
            price_summary(pending_refund_change_confirmation=True),
        ]
        for cap in (None, 0, -100, float("nan"), float("inf"), True):
            candidates.extend([price_summary(max_budget=cap), price_summary(max_budget=cap, primary_cause=""),
                               price_summary(max_budget=cap, reason="????")])
        for data in candidates:
            with self.assertRaises(AssertionError):
                check(data)
            with patch.object(notifier, "safe_log") as log:
                body = self.must_complete(notifier._candidate_price_summary_text, {"candidate_price_summary": data})
            self.assert_budget_degraded(body)
            self.assertTrue(any("[预算口径降级]" in c.args[0] for c in log.call_args_list))
            if data.get("pending_refund_change_confirmation"):
                self.assertIn("退改:资格待确认(支付页核实)", body)
            if data["price_scope"] != data["max_budget_scope"]:
                self.assertIn("最低¥1,200(", body)
        valid = price_summary(lowest=2551)
        self.assertIs(check(valid), True)
        self.assertEqual(notifier._candidate_price_summary_text({"candidate_price_summary": valid}),
                         "候选中最低¥2,551 单人往返(超出预算,不可购)")
        self.assertIs(check(None), True)
        self.assertIs(check({"lowest": 2551, "count": 0}), True)

    def test_g02_no_primary_three_surfaces_and_deliver_notification_degrade_consistently(self):
        payload = no_primary()
        for render in (lambda p: notifier.render_email(p)[1], notifier.render_detail_html,
                       lambda p: notifier.prepare_push_render(notifier.render_pushplus_sections(p)).content):
            body = self.must_complete(render, copy.deepcopy(payload))
            self.assert_budget_degraded(body)
            self.assertIn("最大卡点:预算判断不可用", visible(body))
        other = copy.deepcopy(payload)
        other["no_primary_reason"] = "【去程时间】未满足时间窗"
        other["no_primary_diagnosis"]["primary_cause"] = "outbound_time"
        self.assertEqual(notifier._no_primary_reason(other), "【去程时间】未满足时间窗")
        with patch.object(notifier, "build_no_result_diagnosis", side_effect=lambda *a, **k: diagnosis()):
            for method in ("both", "email", "pushplus", "page_only"):
                for body in self.deliver(method, {}):
                    if body:
                        self.assert_budget_degraded(body)
                        self.assertIn("最大卡点:预算判断不可用", visible(body))

    def test_g03_quota_overview_text_isolates_import_io_json_and_format_exceptions_read_only(self):
        matrix = [
            ("import", [ModuleNotFoundError("module"), ImportError("symbol")]),
            ("settings", [PermissionError("cfg"), OSError("cfg"), ValueError("cfg"), TypeError("cfg"), KeyError("cfg")]),
            ("ledger", [PermissionError("ledger"), json.JSONDecodeError("ledger", "?", 0),
                        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"), RuntimeError("ledger")]),
            ("format", [ValueError("format"), TypeError("format"), KeyError("format"), ZeroDivisionError("format")]),
        ]
        for stage, failures in matrix:
            for failure in failures:
                for original in (None, b"{not-json"):
                    if original is not None:
                        self.ledger.write_bytes(original)
                    with self.quota_fault(stage, failure), patch.object(notifier, "safe_log") as log:
                        self.assertEqual(self.must_complete(notifier._quota_overview_text), FALLBACK)
                    self.assertTrue(any("[配额总览] 展示不可用" in c.args[0] for c in log.call_args_list))
                    self.assertEqual(self.ledger.read_bytes() if self.ledger.exists() else None, original)
                    if original is not None:
                        self.ledger.unlink()
                    self.assertFalse(self.runtime.exists())
        for stage, failure, expected in (
            ("settings", config_loader.RuntimeConfigError("missing"), "配额总览:运行配置不可用(禁止真实API)"),
            ("ledger", api_usage.UsageLedgerReadError("missing"), "配额总览:台账不可用(不得据此恢复配额)"),
        ):
            with self.quota_fault(stage, failure), patch.object(notifier, "safe_log") as log:
                self.assertEqual(self.must_complete(notifier._quota_overview_text), expected)
            log.assert_called()
        with self.quota_fault("format", KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                notifier._quota_overview_text()

    def test_g04_detail_email_and_deliver_notification_survive_quota_overview_failures(self):
        fixture = json.loads((ROOT / "tests/fixtures/frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        self.assertTrue(fixture["recommended_plans"])
        no_plan = {"route": ROUTE, "push_type": "无匹配方案", "recommended_plans": [], "no_primary_reason": "【去程时间】不匹配"}
        incomplete = {"route": ROUTE, "push_type": "数据不完整",
                      "source_degradation": {"data_incomplete": True, "reason": "采集证据不足"}}
        for stage, failure in (("import", ModuleNotFoundError("fixture")), ("settings", PermissionError("fixture")),
                               ("ledger", json.JSONDecodeError("fixture", "?", 0)), ("format", ValueError("fixture"))):
            with self.quota_fault(stage, failure):
                for p in (fixture, no_plan, incomplete):
                    for text in (self.must_complete(notifier.render_email, copy.deepcopy(p))[1],
                                 self.must_complete(notifier.render_detail_html, copy.deepcopy(p))):
                        self.assertIn(FALLBACK, visible(text))
                        self.assertIn("数据来源", text)
                if stage in {"import", "settings"}:
                    for method in ("both", "page_only"):
                        email, detail, _ = self.deliver(method, normal_analysis())
                        self.assertIn(FALLBACK, visible(detail))
                        if method == "both":
                            self.assertIn(FALLBACK, visible(email))

    def test_g05_combined_b11_and_b14_faults_deliver_cleanly_across_all_channels(self):
        for stage, failure in (("import", ModuleNotFoundError("fixture")),
                               ("ledger", json.JSONDecodeError("fixture", "?", 0))):
            with (self.quota_fault(stage, failure),
                  patch.object(notifier, "build_no_result_diagnosis", side_effect=lambda *a, **k: diagnosis())):
                email, detail, push = self.deliver("both", {})
            for body in (email, detail, push):
                self.assert_budget_degraded(body)
                self.assertIn("最大卡点:预算判断不可用", visible(body))
            for body in (email, detail):
                self.assertIn(FALLBACK, visible(body))

    def test_g06_real_collection_quota_and_caliber_hard_gates_remain_strictly_fail_closed(self):
        for stage, failure in (("settings", PermissionError("fixture")), ("import", ModuleNotFoundError("fixture"))):
            with self.quota_fault(stage, failure):
                self.assertEqual(self.must_complete(notifier._quota_overview_text), FALLBACK)
        self.runtime.write_text(json.dumps(runtime_config()), encoding="utf-8")
        source = Mock()
        source.name = "juhe"
        for original in (None, b"{not-json"):
            if original is not None:
                self.ledger.write_bytes(original)
            try:
                with self.assertRaises(api_usage.UsageLedgerReadError):
                    api_usage.load_usage_strict(self.ledger)
                request_cache.reset_for_tests(self.root / "cache")
                with self.assertRaises(api_usage.UsageLedgerReadError):
                    request_cache.start_request_cache_round("r69", track_usage=True, usage_path=self.ledger)
                    request_cache.cached_fetch(source, "PVG", "KIX", "2099-10-01", persist=False, force_fresh=True)
                source.fetch.assert_not_called()
                with self.assertRaises(api_usage.UsageLedgerReadError):
                    main._collection_plan_log_options()
                self.assertEqual(self.ledger.read_bytes() if self.ledger.exists() else None, original)
            finally:
                request_cache.reset_for_tests(None)
        self.runtime.unlink()
        with self.assertRaises(config_loader.RuntimeConfigError):
            main._collection_plan_log_options()
        with self.assertRaises(AssertionError):
            pricing.assert_same_caliber("per_person_roundtrip", "all_passengers_roundtrip")


class TestTrack4Guards(unittest.TestCase):
    def test_g07_protected_files_eof_ast_and_r68_guards_hold(self):
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in (("notifier.py", 18), ("analyzer.py", 7), ("domestic_fare_rules.py", 1)):
            src = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(src) - len(src.rstrip("\n")), count, name)
        locks = {**EXPECTED_MAIN_CHAIN_SHA256, **r61.NOTIFIER_SCOPES,
                 "_round_trip_combo_tags": "911c1e261ba56ab11aa8b491db0ed4d9d9168c709b471baf715db1c9e97f6ec4"}
        self.assertEqual(len(locks), 12)
        text = (ROOT / "notifier.py").read_text(encoding="utf-8")
        funcs = {n.name: n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef)}
        for name, expected in locks.items():
            src = ast.get_source_segment(text, funcs[name])
            self.assertEqual(hashlib.sha256(src.encode("utf-8")).hexdigest(), expected, name)
        r68.TestTrack4Guards("test_g07_existing_byte_eof_ast_and_handoff_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        r68.TestTrack4Guards("test_g08_frozen_surfaces_and_normal_roundtrip_stay_exact").debug()


if __name__ == "__main__":
    unittest.main()
