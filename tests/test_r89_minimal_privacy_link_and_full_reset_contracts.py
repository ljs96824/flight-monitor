"""Initial delivery privacy, message shortening and explicit form resets."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
import hashlib
import io
import json
import logging
import multiprocessing
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import api_usage
import config_loader
import delivery_receipts
from detail_access import delivery_payload_with_detail_token
import main
from notification_config import resolve_notification_privacy_level
import notifier
import plan_tracker
import pushplus_sections as push
import storage
from subscription_repository import LOCAL_OWNER_ID, SubscriptionRepository
import web_form
from web_test_utils import enable_csrf


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
SID = "123e4567-e89b-42d3-a456-426614174000"
SITE = "https://r89.example.invalid"
URL = SITE + "/detail?sub=" + SID
FORM = SITE + "/settings?edit=" + SID
TOKEN = "sec_r89"
KEY = "privacy_level"
ALIAS = "notification_privacy_level"
GOALS = "notification_goals"
PROTECTED = {'main.py': (196217, '341389ebe037cc5e6fb431e00068412dc530722989419d0c6c94fa22174f069c'),
 'delivery_receipts.py': (27157, 'aeb80b0ed6de7f4d998e1989ea92e1ad41971178ee483f638730617d634f719e'),
 'web_form.py': (132908, 'e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9'),
 'notification_config.py': (1941, 'df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452'),
 'form_structure.py': (54341, 'dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe'),
 'form_concepts.py': (37206, 'cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6'),
 'form_pages.py': (77998, 'f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02'),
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
 'storage.py': (47792, '551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3'),
 'plan_tracker.py': (47076, 'b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11')}
ENDINGS = {'notifier.py': 18,
 'main.py': 1,
 'delivery_receipts.py': 1,
 'analyzer.py': 7,
 'pushplus_sections.py': 1,
 'subscription_repository.py': 1}
LOCKS = {'notifier.py': {'build_notification_payload': '5db09e4d9d42c04def2766c544eb02f5fed5e24b2cfe0486a34b0c5d3ff14714',
                 'render_email': '1dda41baa9b20b21fd14b3e703cafcd3b4e1cdbeb0150d617d7024f8ab217955',
                 'render_detail_html': 'cefe927d905e3f0cbe32c7f032dc2f81aa988e84a241eac70587175d86a539f6',
                 'render_pushplus_sections': '75f4f4f448dc777f9e763dc8da6f638fd3da24d7cbe64db15791e4ec97b314a6',
                 '_collected_datetime': '8235991c9e49725d09316ead36531767b153e03bb0bb5bf0d443a1cfb1de4f32',
                 '_collected_time_text': 'f1878902bc91e7db22f147ec1eed56f5d1a1da20df0a49103d590b7ebd20c5e4',
                 '_flight_price_text': '50fe13b9098b059e1fb9be1339db5960cd7167cfc74a827142a48bfe7676f6d8',
                 '_message_collected_time': '893f2892334b4dce92dec5b1ad7470be5b5ba2d90c2136b271c25d221f90b0f9',
                 '_flight_is_daytime_enough': 'eabd426ba8b0f0641d069d76d13cb28711cd8a118d64edf369914a95a8db54e6',
                 '_action_zone_label': '77c25445153ddf08491f8faaa891be65d79290eaeaa78a010ad056bb35ae53a8',
                 '_payload_action_range': '2f7bd55acac47b4d307d40fe8321bd666ae3d5d31a63bb6a54a0e61e3c5d4dc4',
                 '_round_trip_combo_tags': '65520009a2ed49aea80a7d53d40861f1611a98546ae0581e7fb60805bdfccf63'},
 'main.py': {'_notification_tcurve': 'fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a',
             '_notification_forecast': 'c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f',
             '_notification_provenance_context': '0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba',
             '_deliver_notification': 'f2d8c073a3271dadde15f04ec1687a6a8d8f0e6070e4eefc5811d9cfef1e55c3',
             '_process_scheduled_subscription': '62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7',
             'load_file_subscriptions': '0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390'},
 'web_form.py': {'build_subscription': 'd9138bc2be4914a303a116b0fe0321eca8443b2a46147ba2335a5622c2305432'},
 'atomic_json_store.py': {'update_json': '78f415d4292bf9b893aaaab9b76573ea32d9c45a5405cd200d452b7ba07e6b02'}}


def digest(data):
    return hashlib.file_digest(io.BytesIO(data), "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def form_data(data):
    return MultiDict((k, str(v)) for k, values in data.items()
                     for v in (values if isinstance(values, list) else [values]))


def update_worker(path, barrier, change):
    repo = SubscriptionRepository(path)
    barrier.wait(timeout=30)
    if not repo.update(LOCAL_OWNER_ID, SID, change):
        raise RuntimeError("subscription not found")


class PrivacyContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.subs = root / "subscriptions.json"
        self.ledger = root / "receipts.json"
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN=""))
        for obj, key, path in (
            (storage, "DB_PATH", root / "prices.db"),
            (plan_tracker, "DEFAULT_DATA_DIR", root / "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", root / "feedback.json"),
            (config_loader, "RUNTIME_CONFIG_PATH", root / "empty.yaml"),
            (api_usage, "DEFAULT_USAGE_PATH", root / "usage.json"),
            (web_form, "SUBSCRIPTIONS_PATH", self.subs),
            (web_form, "FEEDBACK_PATH", root / "feedback.json"),
            (web_form, "PAGE_PAYLOADS_DIR", root / "pages"),
            (main, "DELIVERY_RECEIPTS_PATH", self.ledger),
            (main, "SUBSCRIPTIONS_PATH", self.subs),
        ):
            self.enterContext(patch.object(obj, key, path))
        self.scenarios = read_json(FIXTURES / "form_normalization_baseline_v1.json")["scenarios"]
        self.fixture = read_json(FIXTURES / "frozen_email/economy_payload.json")
        self.route = dict(origin="PVG", destination="KIX", depart_date="2027-05-10",
                          subscription_id=SID, subscription_form_url=SITE, round_trip=False)

    def assert_private(self, text):
        for word in (URL, FORM, "token=" + TOKEN, "<a href", "网页详情", "详情页"):
            self.assertNotIn(word, text)

    def variants(self, render):
        # Real private notices have only mandatory sections. Add a removable tail.
        tail = push.PushSection("technical", 3, "x" * 2000, False)
        longer = replace(render, sections=render.sections + (tail,))
        regular = push.prepare_push_render(render)
        compact = push.prepare_push_render(longer, compact_chars=20, max_chars=1800)
        minimal = push.prepare_push_render(render, compact_chars=1, max_chars=1)
        self.assertEqual([p.mode for p in (regular, compact, minimal)], ["full", "compact", "minimal"])
        self.assertIn("compact_notice", compact.kept_section_ids)
        self.assertIn("完整内容已按长度限制精简", compact.content)
        for msg in (regular, compact, minimal):
            self.assertNotIn("detail_link", msg.kept_section_ids)
            self.assert_private(msg.content)
        return regular.content, compact.content, minimal.content

    def test_g01_minimal_quoted_and_return_phase_carriers_emit_zero_detail_links_across_direct_nested_and_compacted_paths(self):
        with patch.object(notifier, "get_last_push_price", return_value=None), \
                patch.object(notifier, "get_last_push_snapshot", return_value=None):
            for returning in (False, True):
                flight = deepcopy(self.fixture["recommended_plans"][0]["outbound_flight"])
                route = dict(self.route, depart_date=flight["departure_date"])
                if returning:
                    route.update(processing_phase="return_only", phase_label="返程阶段", original_outbound_date="2026-09-25")
                built = notifier.build_notification_payload(
                    {"all_flights": [flight], "economy_recommendations": [flight]},
                    route_info=route, subscription={"subscription_id": SID, GOALS: {KEY: "minimal"}},
                )
                self.assertEqual(built["detail_url"], URL)
                self.assertTrue(built["recommended_plans"])
                self.assertIn("<h2", notifier.render_detail_html(built))
                for key in (KEY, ALIAS):
                    for scope in ("direct", "nested", "route"):
                        payload = delivery_payload_with_detail_token(built, token=TOKEN)
                        for field in (KEY, ALIAS, GOALS):
                            payload.pop(field, None)
                        info = payload["route_info"] = dict(payload.get("route_info") or {})
                        info.pop(GOALS, None)
                        if scope == "direct":
                            payload[key] = "minimal"
                        else:
                            (payload if scope == "nested" else info)[GOALS] = {key: "minimal"}
                        self.assert_private(" ".join(notifier.render_email(payload)))
                        render = notifier.render_pushplus_sections(payload)
                        self.assertIsNone(render.detail_url)
                        for content in self.variants(render):
                            self.assertIn("航班监控有变动", content)
                            if returning:
                                self.assertIn("返程阶段", content)
                        self.assertEqual(payload["detail_url"], URL + "&token=" + TOKEN)
                self.assertEqual(built["detail_url"], URL)

    def test_g02_minimal_covered_empty_preserves_r41_direction_notices_while_stripping_detail_links_and_tokens(self):
        empty = "covered_empty"
        cases = (
            (empty, None, False, "本次查询完成，所查来源未返回报价"),
            (empty, "quoted", False, "去程所查来源未返回报价；返程已有报价，本轮无法形成完整往返方案"),
            ("quoted", empty, False, "去程已有报价；返程所查来源未返回报价，本轮无法形成完整往返方案"),
            (empty, empty, False, "去程与返程所查来源均未返回报价，本轮无法形成完整往返方案"),
            (empty, None, True, "返程阶段查询完成，所查来源未返回返程报价"),
        )
        coverage = {"pair_records": [dict(origin="PVG", destination="KIX", covered=True)]}
        for going, back, returning, expected in cases:
            for level in ("minimal", "redacted", "full"):
                route = dict(self.route, round_trip=bool(back), notification_goals={ALIAS: level})
                if returning:
                    route.update(processing_phase="return_only", phase_label="返程阶段")
                payload = notifier.build_notification_payload(
                    dict(collection_outcome=going, airport_coverage=coverage, all_flights=[]),
                    return_analysis=dict(collection_outcome=back) if back else None, route_info=route,
                )
                self.assertEqual(payload["detail_url"], URL)
                page = notifier.render_detail_html(payload)
                self.assertIn("查询结果", page)
                self.assertIn(expected, page)
                sent = delivery_payload_with_detail_token(payload, token=TOKEN)
                render = notifier.render_pushplus_sections(sent)
                for content in (notifier.render_email(sent)[1], push.prepare_push_render(render).content):
                    self.assertIn(expected, content)
                    self.assertEqual("PVG→KIX" in content, level == "full")
                    if level == "minimal":
                        self.assert_private(content)
                        self.assertIsNone(render.detail_url)
                        self.assertFalse(any(s.section_id == "detail_link" for s in render.sections))
                    else:
                        self.assertIn("token=" + TOKEN, content)
                        self.assertEqual(render.detail_url, sent["detail_url"])

    def test_g03_minimal_data_incomplete_and_pushplus_degraded_fallbacks_never_reinject_detail_url_or_settings_link(self):
        payload = delivery_payload_with_detail_token(dict(
            route="PVG-KIX", push_type="数据不完整", detail_url=URL, form_url=FORM,
            collection_failures=[dict(direction="返程", reason="sensitive failure")],
            collection_outcome="panel_uncollected", privacy_level="minimal",
        ), token=TOKEN)
        render = notifier.render_pushplus_sections(payload)
        self.assertIsNone(render.detail_url)
        for text in (notifier.render_email(payload)[1], *self.variants(render)):
            self.assert_private(text)
            self.assertIn("数据不完整", text)
            self.assertIn("技术细节已隐藏", text)
            self.assertNotIn("sensitive failure", text)
        full = notifier.render_pushplus_sections(dict(payload, privacy_level="full"))
        self.assertEqual(full.detail_url, payload["detail_url"])
        compact = push.prepare_push_render(full, compact_chars=1)
        self.assertEqual(compact.mode, "compact")
        kept = [s.html for s in full.sections if s.mandatory and s.html]
        self.assertEqual(compact.content, "<br>".join(kept + [push.COMPACT_NOTICE]))
        minimal = push.prepare_push_render(full, compact_chars=1, max_chars=1)
        self.assertEqual(minimal.mode, "minimal")
        self.assertIn("detail_link", minimal.kept_section_ids)
        parts = {s.section_id: s.html for s in full.sections}
        self.assertIn("token=" + TOKEN, parts["detail_link"])
        self.assertEqual(minimal.content, "<br>".join([
            "当前判断:通知内容较长,请查看网页详情", parts["current_price"],
            "购买条件:以支付页最终价格、库存和票规为准", "首选方案概要:完整航班信息见网页详情",
            parts["detail_link"], parts["data_freshness"], "提示:最终价、库存、行李和票规以各平台支付页为准",
        ]))

    def form(self, level):
        fields = dict(self.scenarios["solo_minimal"]["form_input"], form_page="full",
                      subscription_index=SID, monitor_mode="precise", depart_date="2027-05-10",
                      notification_method="both", notification_email="old@example.invalid",
                      notification_privacy_level=level)
        return form_data(fields)

    def seed(self, level, key=KEY):
        sub = web_form.build_subscription(self.form("full"))
        sub["subscription_id"] = SID
        sub[GOALS][key] = level
        self.subs.write_text(json.dumps([sub]), encoding="utf-8")
        return sub

    def client(self):
        self.enterContext(patch.dict(web_form.app.config, TESTING=True))
        self.start = self.enterContext(patch.object(
            web_form, "start_background_collection", return_value={"status": "started", "entrypoint": "web"},
        ))
        client = web_form.app.test_client()
        enable_csrf(client)
        return client

    def selected(self, client, level):
        before = self.subs.read_bytes()
        response = client.get("/settings?edit=" + SID)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.subs.read_bytes(), before)
        selector = re.search(r'<select[^>]*name="notification_privacy_level"[^>]*>(.*?)</select>',
                             response.get_data(as_text=True), re.S)
        self.assertIsNotNone(selector)
        self.assertEqual(re.findall(r'<option value="([^"]+)" selected', selector.group(1)), [level])

    def level(self, goals, expected):
        self.assertEqual(resolve_notification_privacy_level(goals), expected)
        self.assertNotIn(ALIAS, goals)
        if expected == "full":
            self.assertNotIn(KEY, goals)
        else:
            self.assertEqual(goals[KEY], expected)

    def edit(self, client, level):
        self.start.reset_mock()
        response = client.post("/subscribe", data=self.form(level))
        self.assertEqual(response.status_code, 302)
        self.start.assert_called_once()
        saved, = read_json(self.subs)
        self.assertEqual(saved["subscription_id"], SID)
        self.level(saved[GOALS], level)
        self.selected(client, level)
        return saved

    def test_g04_web_settings_edit_roundtrips_minimal_and_redacted_back_to_default_full_without_residual_keys(self):
        client = self.client()
        for key, level in ((KEY, "minimal"), (KEY, "redacted"), (ALIAS, "minimal")):
            self.seed(level, key)
            self.selected(client, level)
            self.edit(client, "full")
        for level in ("redacted", "minimal", "full"):
            self.edit(client, level)

    def race(self, left, right):
        context = multiprocessing.get_context("spawn")
        barrier = context.Barrier(2)
        workers = [context.Process(target=update_worker, args=(self.subs, barrier, update))
                   for update in (left, right)]
        try:
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=50)
            self.assertEqual([p.exitcode for p in workers], [0, 0])
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
        return read_json(self.subs)[0]

    def test_g05_repository_update_distinguishes_full_form_reset_explicit_privacy_patch_and_unrelated_partial_patch(self):
        repo = SubscriptionRepository(self.subs)

        def update(change):
            result = repo.update(LOCAL_OWNER_ID, SID, change)
            self.assertEqual(read_json(self.subs), [result])
            return result[GOALS]

        budget = {"hard_constraints": {"max_budget": 3000}}
        methods = [{GOALS: dict(method="email")}, {GOALS: dict(method="email", email="new@example.invalid")}]
        for old in ("minimal", "redacted"):
            self.seed(old)
            complete = web_form.build_subscription(self.form("full"))
            self.assertNotIn(KEY, complete[GOALS])
            self.level(update(complete), "full")
            self.seed(old)
            self.level(update({GOALS: complete[GOALS]}), "full")
            for key in (KEY, ALIAS):
                for value in ("full", " FuLL ", None, "", "  "):
                    before = self.seed(old)[GOALS]
                    result = update({GOALS: {key: value}})
                    self.level(result, "full")
                    for field in ("method", "email", "frequency"):
                        self.assertEqual(result[field], before[field])
                self.seed(old, ALIAS)
                self.level(update({GOALS: {key: " ReDacted "}}), "redacted")
                self.level(update({GOALS: {key: " MINIMAL "}}), "minimal")
            for change in [budget, *methods]:
                self.seed(old)
                self.level(update(change), old)
            self.seed(old)
            self.level(update({GOALS: {KEY: "unsupported"}}), old)
            self.seed(old)
            self.level(update({GOALS: {ALIAS: "unsupported"}}), old)
            update({GOALS: {KEY: "full"}})
            self.assertEqual(update({GOALS: {KEY: "unsupported"}})[KEY], "unsupported")
            for change, expected in ((methods[1], old), ({GOALS: {ALIAS: "full"}}, "full")):
                self.seed(old)
                saved = self.race(budget, change)
                self.assertEqual(saved["hard_constraints"]["max_budget"], 3000)
                self.level(saved[GOALS], expected)
                if expected != "full":
                    self.assertEqual(saved[GOALS]["email"], "new@example.invalid")

    def test_g06_end_to_end_initial_delivery_and_post_reset_delivery_enforce_privacy_and_keep_page_generation(self):
        client = self.client()
        self.enterContext(delivery_receipts.retry_attempt())
        self.enterContext(patch.object(main, "feedback_acknowledgement", return_value=""))
        self.enterContext(patch.object(main, "persist_notification_payload"))
        self.enterContext(patch.object(main, "_raw_delivery_payload_with_detail_token",
                                       side_effect=lambda payload: delivery_payload_with_detail_token(
                                           payload, token=TOKEN)))
        email = self.enterContext(patch.object(main, "send_email", return_value=True))
        channel = self.enterContext(patch.object(main, "send", return_value=True))
        page = self.enterContext(patch.object(main, "_save_result_for_page", return_value=True))
        sub = self.seed("minimal")
        empty = {"collection_outcome": "covered_empty", "all_flights": []}
        incomplete = dict(empty, collection_failures=[{"direction": "去程", "reason": "offline"}])

        def deliver(record, analysis):
            for mock in (email, channel, page):
                mock.reset_mock()
            self.assertTrue(main._deliver_notification(record, "PVG-KIX", {
                "analysis_result": analysis, "route_info": dict(self.route),
            }), self.output.getvalue())
            page.assert_called_once()
            email.assert_called_once()
            channel.assert_called_once()
            identity, html, payload = page.call_args.args
            self.assertEqual(identity, SID)
            self.assertIn("<h2", html)
            self.assertEqual(payload["detail_url"], URL)
            return email.call_args.args[2], channel.call_args.args[0]

        for analysis in (empty, incomplete):
            channel.return_value = analysis is empty
            body, render = deliver(sub, analysis)
            self.assert_private(body)
            self.assertIsNone(render.detail_url)
            for content in self.variants(render):
                if analysis is incomplete:
                    self.assertIn("数据不完整", content)
                    self.assertIn("技术细节已隐藏", content)
        old = delivery_receipts.read_ledger(self.ledger)["events"][-1]
        self.assertEqual(old["privacy_level"], "minimal")
        self.assertEqual(old["channels"]["pushplus"]["compensation_state"], "pending")
        self.assertIn("token=" + TOKEN, old["delivery_payload"]["detail_url"])
        full = self.edit(client, "full")
        channel.reset_mock()
        channel.return_value = True
        summary = main.compensate_pending_notifications(self.ledger, self.subs)
        self.assertEqual(summary["compensated"], 1)
        channel.assert_called_once()
        retry = channel.call_args.args[0]
        self.assertIsNone(retry.detail_url)
        self.variants(retry)
        body, render = deliver(full, empty)
        for text in (body, push.prepare_push_render(render).content):
            self.assertIn("token=" + TOKEN, text)
            self.assertIn("<a href", text)

    def test_g07_independent_protected_modules_eof_newlines_and_ast_locks(self):
        self.assertEqual((len(PROTECTED), len(ENDINGS), sum(map(len, LOCKS.values()))), (24, 6, 20))
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), digest(raw)), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        for name, functions in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            for function, expected in functions.items():
                node, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function]
                self.assertEqual(digest(ast.get_source_segment(source, node).encode("utf-8")), expected, function)

    def test_g08_independent_frozen_three_surfaces_form_baselines_and_roundtrip_baseline(self):
        from tests.test_return_phase_processing import ReturnPhaseProcessingTest

        outputs = (
            (notifier.render_email(deepcopy(self.fixture))[1],
             53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (push.prepare_push_render(notifier.render_pushplus_sections(deepcopy(self.fixture))).content,
             5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (notifier.render_detail_html(deepcopy(self.fixture)),
             54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        )
        for content, size, expected in outputs:
            raw = content.encode("utf-8")
            self.assertEqual((len(raw), digest(raw)), (size, expected))
        self.assertEqual(len(self.scenarios), 11)
        for name, case in self.scenarios.items():
            for page in ("quick", "full"):
                form = form_data(case["form_input"])
                form["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        result = unittest.TestResult()
        unittest.TestSuite([ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
