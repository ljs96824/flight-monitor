"""Compensation must never resend an offer under a looser privacy policy."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
import html
import io
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import config_loader
import delivery_receipts as dr
import main
import notifier
import plan_tracker
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
LEVELS = ("full", "redacted", "minimal")
NOW = "2026-12-20T12:00:00+00:00"
TIGHT = "cancelled_privacy_tightened"
INVALID = "cancelled_privacy_invalid"


def _capture(fn, *args):
    try:
        return fn(*args), None
    except Exception as exc:
        return None, exc


def fixture():
    return json.loads((FIXTURES / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))


class PrivacyCompensation(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "receipts.json"
        self.subs = root / "subscriptions.json"
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN=""))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root / "empty.yaml"))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", root / "plans"))
        self.enterContext(dr.retry_attempt())
        self.enterContext(patch.object(dr, "timestamp", return_value=NOW))
        self.renders = {
            "email": self.enterContext(patch.object(main, "render_email", wraps=main.render_email)),
            "pushplus": self.enterContext(patch.object(main, "render_pushplus_sections", wraps=main.render_pushplus_sections)),
        }
        self.sends = {c: self.enterContext(patch.object(main, fn, return_value=True))
                      for c, fn in (("email", "send_email"), ("pushplus", "send"))}
        self.persist = self.enterContext(patch.object(main, "persist_notification_payload"))
        self.commit = self.enterContext(patch.object(dr, "commit_channel_attempt", wraps=dr.commit_channel_attempt))

    def seed(self, method, level="full", current="minimal", *, accepted=None, real=False):
        for channel, render in self.renders.items():
            render.reset_mock(side_effect=True)
            if not real:
                render.return_value = ("subject", "body", {}) if channel == "email" else "body"
            self.sends[channel].reset_mock(side_effect=True)
        self.persist.reset_mock()
        self.commit.reset_mock()
        goals = dict(method=method, email="sink@example.invalid", topic="old", privacy_level=level)
        self.sub = dict(id="trip", notification_goals=dict(goals, privacy_level=current))
        payload = fixture() if real else {"route": "A-B", "current_price": 42983}
        if real:
            payload["detail_url"] = "https://r88.invalid/detail"
            payload.get("route_info", {}).pop("notification_goals", None)
        if level != "full":
            payload["notification_privacy_level"] = level
        self.original = deepcopy(payload)
        dr.begin_attempt(payload, payload)
        self.event = dr.new_event(
            dr.take_attempt(), subscription_id="trip", subscription_label="example", route="A-B",
            method=method, recipient_email=goals["email"], pushplus_title="notice",
            email_sent=accepted == "email", pushplus_sent=accepted == "pushplus",
            aborted=None, error_channel=None, notification_goals=goals,
        )
        self.assertEqual(payload, self.original)
        self.assertEqual(self.event["delivery_payload"], self.original)
        self.ledger = dict(schema_version="delivery_receipts_v1", events=[], baselines={})
        dr._append_event(self.ledger, self.event)

    def save(self):
        dr.write_ledger(self.path, self.ledger)
        main.write_text_atomic(self.subs, json.dumps([self.sub] if self.sub else []))

    def scan(self):
        result, error = _capture(main.compensate_pending_notifications, self.path, self.subs)
        self.assertIsNone(error)
        return result

    def latest(self):
        return dr.read_ledger(self.path)["events"][0]

    def no_dispatch(self, renders=0):
        self.assertEqual(sum(m.call_count for m in self.renders.values()), renders)
        for send in self.sends.values():
            send.assert_not_called()
        self.commit.assert_not_called()
        self.persist.assert_not_called()
        self.assertEqual(dr.read_ledger(self.path)["baselines"], {})

    def matrix(self, channel):
        for level in LEVELS:
            for current in LEVELS:
                case = (channel, level, current)
                self.seed(channel, level, current, real=True)
                self.save()
                result = self.scan()
                event = self.latest()
                state = event["channels"][channel]
                self.assertEqual(event.get("privacy_level"), level, case)
                self.assertEqual(event["delivery_payload"], self.original, case)
                self.assertEqual(self.scan()["checked"], 0, case)
                if LEVELS.index(current) > LEVELS.index(level):
                    self.assertEqual((result["cancelled"], state["compensation_state"], state["reason_code"]),
                                     (1, "cancelled", TIGHT), case)
                    self.assertEqual((state["event_privacy_level"], state["current_privacy_level"],
                                      state["terminated_at"], state["compensation_attempts"]), (level, current, NOW, 0))
                    self.assertFalse(event["snapshot_persisted"])
                    self.no_dispatch()
                    continue
                self.assertEqual((result["compensated"], state["compensation_attempts"]), (1, 1), case)
                self.assertTrue(event["snapshot_persisted"])
                self.commit.assert_called_once()
                self.persist.assert_called_once_with(self.original)
                render, send = self.renders[channel], self.sends[channel]
                render.assert_called_once()
                send.assert_called_once()
                self.assertEqual(render.call_args.args[0]["notification_privacy_level"], level)
                args = send.call_args.args
                if channel == "email":
                    body = args[2]
                    if level != "full":
                        self.assertFalse(args[3])
                else:
                    body = notifier._prepare_pushplus_content(args[0])
                text = html.unescape(re.sub("<[^>]+>", "", body))
                self.assertEqual((bool(re.search(r"(?<!\d)42,?983(?!\d)", text)),
                                  "¥42,000-42,999" in text, "https://r88.invalid/detail" in body),
                                 (level == "full", level == "redacted", level == "full"), case)

    def test_g01_email_privacy_matrix(self):
        self.matrix("email")

    def test_g02_pushplus_privacy_matrix(self):
        self.matrix("pushplus")

    def test_g03_siblings_and_legacy_v1(self):
        for accepted in (*dr.CHANNELS, None):
            self.seed("both", accepted=accepted)
            self.event["snapshot_persisted"] = bool(accepted)
            self.save()
            self.assertEqual(self.scan()["cancelled"], 1 if accepted else 2)
            self.no_dispatch()
            after = self.latest()
            self.assertEqual(after["snapshot_persisted"], bool(accepted))
            for channel, state in after["channels"].items():
                if channel == accepted:
                    self.assertEqual(state, self.event["channels"][channel])
                else:
                    self.assertEqual(state["reason_code"], TIGHT)
        for channel in dr.CHANNELS:
            for values, current, expected in (
                ({}, "minimal", None), ({}, None, "full"), ({"privacy_level": " "}, "", "full"),
                ({"notification_privacy_level": None}, "full", "full"),
                ({"privacy_level": " REDACTED "}, "full", "redacted"),
                ({"notification_privacy_level": "minimal"}, "redacted", "minimal"),
            ):
                self.seed(channel)
                self.event.pop("privacy_level", None)
                self.event["delivery_payload"].update(values)
                goals = self.sub["notification_goals"]
                goals.pop("privacy_level")
                goals["notification_privacy_level"] = current
                self.save()
                result = self.scan()
                self.assertNotIn("privacy_level", self.latest())
                self.assertEqual(self.latest()["delivery_payload"], self.event["delivery_payload"])
                if expected is None:
                    self.assertEqual(result["cancelled"], 1)
                    self.no_dispatch()
                else:
                    self.assertEqual(result["compensated"], 1)
                    self.assertEqual(self.renders[channel].call_args.args[0]["notification_privacy_level"], expected)

    def test_g04_invalid_privacy_fails_closed(self):
        dirty = "unsafe-privacy-value"
        for channel in dr.CHANNELS:
            for where in ("event", "payload", "current", "nested", "route"):
                for value in (dirty, False, 1, [], {}, "conflict", "shadow"):
                    self.seed(channel, current="full")
                    payload = self.event["delivery_payload"]
                    fields = dict(privacy_level=value)
                    if value in ("conflict", "shadow"):
                        fields = dict(privacy_level="full" if value == "conflict" else " ",
                                      notification_privacy_level="minimal")
                    scopes = {"event": self.event, "payload": payload, "current": self.sub["notification_goals"],
                              "nested": payload.setdefault("notification_goals", {}),
                              "route": payload.setdefault("route_info", {}).setdefault("notification_goals", {})}
                    scopes[where].update(fields)
                    self.invalid(channel, (where, value))
            for kind in ("missing", "payload", "current", "nested", "mismatch", "origin"):
                self.seed(channel, dirty if kind == "origin" else "full", "full")
                if kind == "missing":
                    del self.event["delivery_payload"]
                elif kind == "payload":
                    self.event["delivery_payload"] = []
                elif kind == "current":
                    self.sub["notification_goals"] = ["invalid"]
                elif kind == "nested":
                    self.event["delivery_payload"]["notification_goals"] = {"privacy_level": "minimal"}
                elif kind == "mismatch":
                    self.event["privacy_level"] = "minimal"
                else:
                    self.assertNotEqual(self.event.get("privacy_level"), dirty)
                    self.event["delivery_payload"].pop("notification_privacy_level")
                self.invalid(channel, kind)

    def invalid(self, channel, case):
        self.save()
        self.assertEqual(self.scan()["cancelled"], 1, case)
        state = self.latest()["channels"][channel]
        self.assertEqual((state["compensation_state"], state["reason_code"], state["compensation_attempts"]),
                         ("cancelled", INVALID, 0), case)
        self.assertRegex(state["privacy_error"], r"^[a-z_]+$")
        for name in ("event_privacy_level", "current_privacy_level"):
            self.assertIn(state[name], (*LEVELS, None))
        self.assertNotRegex(json.dumps(state) + self.output.getvalue(), "unsafe-privacy-value|sink@example")
        self.no_dispatch()

    def test_g05_existing_priority_and_manual_requeue(self):
        for channel in dr.CHANNELS:
            for action in ("requeue_pending", "cancel"):
                self.seed(channel)
                self.event["channels"][channel].update(status="timeout_unknown",
                                                       compensation_state="manual_review_blocked")
                self.save()
                self.assertEqual(self.scan()["blocked"], 1)
                self.assertEqual(len(dr.list_manual_review_claims(self.path)), 1)
                self.assertEqual(self.latest(), self.event)
                dr.resolve_manual_review_claim(self.path, event_id=self.event["event_id"], channel=channel,
                                               resolution=action)
                summary = self.scan()
                self.assertEqual(summary["blocked"], 0)
                self.assertEqual(summary["cancelled"], int(action == "requeue_pending"))
                self.assertEqual(self.latest()["channels"][channel]["reason_code"],
                                 TIGHT if action == "requeue_pending" else "manual_review_cancelled")
                self.assertFalse(dr.list_manual_review_claims(self.path))
                self.no_dispatch()
            for reason in ("cancelled_subscription_deleted", "cancelled_subscription_paused",
                           "cancelled_channel_disabled", "cancelled_recipient_changed",
                           "superseded_by_newer_event", "expired_ttl", TIGHT):
                self.seed(channel)
                goals = self.sub["notification_goals"]
                if reason == "cancelled_subscription_deleted":
                    self.sub = None
                elif reason == "cancelled_subscription_paused":
                    self.sub.update(paused=True, notification_goals=[])
                elif reason == "cancelled_channel_disabled":
                    goals["method"] = "page_only"
                elif reason == "cancelled_recipient_changed":
                    goals.update(email="other@example.invalid", topic="other")
                elif reason == "superseded_by_newer_event":
                    newer = deepcopy(self.event)
                    newer["event_id"] = "later"
                    newer["channels"][channel].update(status="accepted", compensation_state="none")
                    dr._append_event(self.ledger, newer)
                self.event["created_at"] = ("2026-12-20T00:00:00Z" if reason == TIGHT
                                            else "2026-12-19T23:59:59Z")
                self.save()
                self.scan()
                self.assertEqual(self.latest()["channels"][channel]["reason_code"], reason)
                self.no_dispatch()
            self.seed(channel)
            self.event["channels"][channel].update(compensation_state="exhausted", compensation_attempts=3)
            self.save()
            self.assertEqual(self.scan()["exhausted"], 1)
            self.assertEqual(self.latest(), self.event)
            self.no_dispatch()

    def test_g06_abort_undispatched_claim_and_preserve_cas(self):
        claim = main._claim_next_compensation
        for channel in dr.CHANNELS:
            for phase in ("claimed", "rendered"):
                for change in ("tighten", "pause", "cancel", "replace"):
                    self.seed(channel, current="full")
                    state = self.event["channels"][channel]
                    state.update(compensation_attempts=1, error_type="Before")
                    self.save()
                    reserved = []

                    def change_policy():
                        ledger = dr.read_ledger(self.path)
                        live = ledger["events"][0]["channels"][channel]
                        reserved.append((live["compensation_attempts"], live["compensation_state"]))
                        if change == "cancel":
                            dr.resolve_manual_review_claim(self.path, event_id=self.event["event_id"],
                                                           channel=channel, resolution="cancel",
                                                           expected_attempt_id=live["claim_attempt_id"])
                        elif change == "replace":
                            live["claim_attempt_id"] = "replacement"
                            dr.write_ledger(self.path, ledger)
                        else:
                            if change == "pause":
                                self.sub["paused"] = True
                            else:
                                self.sub["notification_goals"]["privacy_level"] = "minimal"
                            main.write_text_atomic(self.subs, json.dumps([self.sub]))

                    def after_claim(*args, **kwargs):
                        result = claim(*args, **kwargs)
                        if result and phase == "claimed":
                            change_policy()
                        return result

                    def render(payload):
                        if phase == "rendered":
                            change_policy()
                        return ("subject", "body", {}) if channel == "email" else "body"

                    self.renders[channel].side_effect = render
                    with patch.object(main, "_claim_next_compensation", side_effect=after_claim):
                        summary = self.scan()
                    self.assertEqual(reserved, [(2, "manual_review_blocked")])
                    self.no_dispatch(int(phase == "rendered"))
                    after = self.latest()["channels"]
                    sibling = "email" if channel == "pushplus" else "pushplus"
                    self.assertEqual(after[sibling], self.event["channels"][sibling])
                    final = after[channel]
                    if change in ("cancel", "replace"):
                        self.assertEqual((summary["claim_conflicts"], summary["cancelled"]), (1, 0))
                        if change == "cancel":
                            self.assertEqual(final["reason_code"], "manual_review_cancelled")
                        else:
                            self.assertEqual(final["claim_attempt_id"], "replacement")
                    else:
                        self.assertEqual((summary["cancelled"], summary["claim_conflicts"]), (1, 0))
                        self.assertEqual(final["reason_code"], TIGHT if change == "tighten"
                                         else "cancelled_subscription_paused")
                        self.assertEqual(final["terminated_at"], NOW)
                        for key in ("status", "error_type", "compensation_attempts"):
                            self.assertEqual(final[key], state[key])
                        self.assertNotIn("claimed_at", final)
                        self.assertNotIn("claim_attempt_id", final)
            self.seed(channel, current="full")
            self.save()
            self.renders[channel].side_effect = ValueError("bad render")
            for count in (1, 2, 3):
                self.scan()
                final = self.latest()["channels"][channel]
                self.assertEqual((final["status"], final["reason_code"], final["compensation_attempts"]),
                                 ("not_attempted", "content_prepare_error", count))
            self.assertEqual(final["compensation_state"], "exhausted")
            self.sends[channel].assert_not_called()
            self.seed(channel, current="full")
            self.save()
            self.sends[channel].side_effect = TimeoutError()
            self.assertEqual(self.scan()["blocked"], 1)
            self.assertEqual(self.scan()["checked"], 0)
            self.sends[channel].assert_called_once()


class IndependentGuards(unittest.TestCase):
    def test_g07_independent_protected_modules_and_ast(self):
        protected = {
            'form_structure.py': (54341, 'dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe'),
            'form_concepts.py': (37206, 'cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6'),
            'companion_constraints.py': (3037, 'a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b'),
            'constraint_summary.py': (3595, 'ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b'),
            'constraint_fingerprint.py': (11459, 'b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9'),
            'cabin_allocation.py': (7001, '4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc'),
            'domestic_fare_rules.py': (8262, '73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44'),
            'mixed_cabin.py': (12079, 'cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2'),
            'price_estimator.py': (24491, '9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f'),
            'pricing.py': (5055, 'fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390'),
            'email_notifier.py': (12567, '9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89'),
            'subscription_preflight.py': (5492, 'e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6'),
            'api_usage.py': (28180, '2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b'),
            'config_loader.py': (8088, '198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0'),
            'runtime_backup.py': (47264, '9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb'),
            'runtime_restore.py': (37529, 'd966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1'),
            'analyzer.py': (582281, 'b3c920c3115ff5c347d511cffff9f225fc2bcaec3c4d0d5d0a5a7964e6957213'),
            'notifier.py': (673917, 'bbaaa1c8c8209e003583f4cabffe03444881e271bc98544d3ab8c48d5093afd8'),
            'web_form.py': (132908, 'e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9'),
            'form_pages.py': (77998, 'f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02'),
            'storage.py': (47792, '551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3'),
            'plan_tracker.py': (47076, 'b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11'),
            'notification_config.py': (1941, 'df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452'),
        }
        locks = {
            '_notification_tcurve': 'fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a',
            '_notification_forecast': 'c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f',
            '_notification_provenance_context': '0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba',
            '_deliver_notification': 'f2d8c073a3271dadde15f04ec1687a6a8d8f0e6070e4eefc5811d9cfef1e55c3',
            '_process_scheduled_subscription': '62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7',
            'load_file_subscriptions': '0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390',
        }
        self.assertEqual((len(protected), len(locks)), (23, 6))
        for name, expected in protected.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), sha256(raw).hexdigest()), expected, name)
        for name in ("main.py", "delivery_receipts.py"):
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            self.assertEqual(len(source) - len(source.rstrip("\n")), 1)
        source = (ROOT / "main.py").read_text(encoding="utf-8-sig")
        tree = ast.parse(source)
        for name, expected in locks.items():
            node, = [x for x in tree.body if isinstance(x, ast.FunctionDef) and x.name == name]
            segment = ast.get_source_segment(source, node)
            self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), expected)
            if name == "_deliver_notification":
                self.assertEqual(sum(isinstance(x, ast.keyword) and x.arg == "title" and
                                     isinstance(x.value, ast.BinOp) for x in ast.walk(node)), 2)
        calls = [x for x in ast.walk(tree) if isinstance(x, ast.Call) and isinstance(x.func, ast.Name)
                 and x.func.id == "start_request_cache_round"]
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertTrue({"workload_class", "entrypoint"} <= {k.arg for k in call.keywords})
        guard = ast.parse('if __name__ == "__main__":\n    raise SystemExit(run_cli())')
        self.assertEqual(ast.dump(tree.body[-1]), ast.dump(guard.body[0]))

    def test_g08_independent_frozen_outputs_forms_and_roundtrip(self):
        from tests.test_return_phase_processing import ReturnPhaseProcessingTest

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1"))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root / "empty.yaml"))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", root / "plans"))
        payload = fixture()
        expected = {
            'email': (53307, '1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b'),
            'pushplus': (5552, '2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff'),
            'detail': (54248, 'e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6'),
        }
        outputs = dict(email=notifier.render_email(deepcopy(payload))[1],
                       pushplus=notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content,
                       detail=notifier.render_detail_html(deepcopy(payload)))
        for name, text in outputs.items():
            raw = text.encode("utf-8")
            self.assertEqual((len(raw), sha256(raw).hexdigest()), expected[name], name)
        baseline = json.loads((FIXTURES / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(baseline["scenarios"]), 11)
        for name, case in baseline["scenarios"].items():
            for page in ("quick", "full"):
                form = MultiDict((key, str(v)) for key, value in case["form_input"].items()
                                 for v in (value if isinstance(value, list) else [value]))
                form["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        result = unittest.TestResult()
        unittest.TestSuite([ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
