"""R70 flexible-return preflight and local channel compensation contracts."""
import ast
from contextlib import redirect_stdout
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import smtplib
import socket
import tarfile
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import api_usage
import collection_plan
import config_loader
import main
import notifier
import plan_tracker
import request_cache
import storage
from scripts.list_expired_subs import list_expired
from subscription_preflight import evaluate_subscription_preflight
from test_runtime_backup import _runtime_fixture, _empty_permission_metadata
from tests import test_r69_budget_and_quota_display_exception_isolation_contracts as r69

try:
    import delivery_receipts
except ModuleNotFoundError as exc:
    if exc.name != "delivery_receipts":
        raise
    delivery_receipts = None


ROOT = Path(__file__).resolve().parents[1]
ROUTE = "PVG-KIX"
SUB_ID = "31408294-f61a-439a-8d4c-c7656b28af26"
TO = "r70-private-recipient@example.invalid"
SMTP_USER = "r70-user-secret@example.invalid"
SMTP_PASS = "r70-password-canary-d9b652"
PUSH_TOKEN = "r70-token-canary-73d64c"
REASON = "expired_outbound_unsupported_roundtrip"
PROTECTED = {
    "analyzer.py": (582281, "b3c920c3115ff5c347d511cffff9f225fc2bcaec3c4d0d5d0a5a7964e6957213"),
    "collection_plan.py": (40824, "855215c759e4d93145ef0f82dd6d4895faeedc3bd50e3806920c5aa85c897f82"),
    "basket_collect.py": (39889, "ea960f9af597e70450920796fe398f238d161eb0c28071c136f853f158572f06"),
    "request_cache.py": (53260, "9be193cf38f23c2ee507d9e9a40a3b0d8a7f782cbcb807662b1f4423d8ece3a3"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "quota_policy.py": (8899, "ae50bb4bc56079044f94ccc95880e299fd363e6a0db885f8f3d53f6f5bc997aa"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "plan_tracker.py": (47076, "b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11"),
    "detail_publish.py": (4923, "3a4669eac9423b0c978c318bfc3b7d48222ba5b82dcf4162a3971d7164baa63f"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "tests/test_r48_email_fault_isolation_contracts.py": (11678, "09b58e93ec5989f977ae52aa4808baf653ec21e46f4e08bf6bf320c228453ca1"),
    "tests/test_r55_cli_exit_and_telemetry_isolation_contracts.py": (25821, "cb698aaba6abfaa3686210852c3e380857a598d6c8b58b9ff5af2b9ce282d45a"),
    "test_expired_subscription_guard.py": (7794, "7a0c7544045ce95a76c0e2b61d0db7a5c46cfa82f07b072cf785020626fa22a0"),
    "tests/test_return_phase_processing.py": (36453, "20528d1b188a944d9554647c63be6be09bc57d022af55c72cdfb61c57448901a"),
    "test_legacy_notification_renderer_retirement.py": (5537, "a857e99def8d55d03a4589e4ff018071d67bfbc182b90884be4d0f890323edea"),
}


def excursion(**changes):
    return dict(
        id=SUB_ID, name="r70-contract", origin="PVG", destination="KIX",
        depart_date="2026-08-10", return_date="2026-08-20", round_trip=True,
        date_flexibility=3, **changes,
    )


def scenarios():
    first = excursion()
    second = {**first, "date_flexibility": 0, "return_date": "2026-08-15", "return_date_flexibility": 3}
    same = {**first, "depart_date": "2026-08-15", "return_date": None,
            "date_flexibility": 0, "same_day_round_trip": True}
    return [(first, date(2026, 8, 12)), (second, date(2026, 8, 16)), (same, date(2026, 8, 16))]


def sub_for(method, email=TO):
    return {"id": SUB_ID, "name": "r70-contract", "notification_goals": {"method": method, "email": email}}


def payload():
    return {"push_type": "r70", "route": ROUTE, "subscription_id": SUB_ID,
            "recommendation": {"price": 1200}, "detail_url": ""}


class BehaviorContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.receipt = self.root / "delivery_receipts.json"
        self.subscriptions = self.root / "subscriptions.json"
        self.usage = self.root / "api_usage.json"
        self.runtime = self.root / "runtime_config.yaml"
        for module, attr, path in (
            (main, "SUBSCRIPTIONS_PATH", self.subscriptions), (main, "API_USAGE_PATH", self.usage),
            (main, "RUNTIME_SETTINGS_PATH", self.runtime), (api_usage, "DEFAULT_USAGE_PATH", self.usage),
            (config_loader, "RUNTIME_CONFIG_PATH", self.runtime), (storage, "DB_PATH", self.root / "prices.db"),
            (collection_plan, "RUNTIME_CONFIG_PATH", self.runtime), (main, "ROUND_LOG_ROOT", self.root / "rounds"),
            (plan_tracker, "DEFAULT_DATA_DIR", self.root / "plans"),
            (plan_tracker, "DEFAULT_FEEDBACK_PATH", self.root / "feedback.json"),
            (notifier, "NOTIFICATIONS_LOG", self.root / "notifications.txt"),
        ):
            self.enterContext(patch.object(module, attr, path))
        self.enterContext(patch.object(main, "log_retention_dry_run"))
        self.runtime.write_text(json.dumps(r69.runtime_config()), encoding="utf-8")
        self.usage.write_text(json.dumps({"version": 2, "dates": {}, "entries": []}), encoding="utf-8")
        self.addCleanup(request_cache.reset_for_tests, None)
        self.enterContext(patch.object(main, "DELIVERY_RECEIPTS_PATH", self.receipt, create=True))
        self.enterContext(patch.dict(os.environ, {"NO_LIVE_API": "1", "SHARED_DETAIL_TOKEN": ""}))
        for item in ("socket.create_connection", "socket.getaddrinfo", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(item, side_effect=AssertionError("offline transport sentinel")))
        self.enterContext(patch.object(notifier.httpx, "post", side_effect=AssertionError("offline transport sentinel")))
        self.enterContext(patch.object(main, "build_notification_payload", side_effect=lambda **kw: payload()))
        self.enterContext(patch.object(main, "render_email", return_value=("subject", "<p>email</p>", {})))
        self.enterContext(patch.object(main, "render_detail_html", return_value="<p>detail</p>"))
        self.enterContext(patch.object(main, "render_pushplus_sections", return_value="<p>push</p>"))
        self.enterContext(patch.object(main, "_save_result_for_page", return_value={"target_reached": True}))
        self.persist = self.enterContext(patch.object(main, "persist_notification_payload"))
        self.enterContext(patch.object(main, "feedback_acknowledgement", return_value=None))
        if delivery_receipts is not None:
            self.addCleanup(delivery_receipts.take_attempt)

    def assert_available(self):
        self.assertIsNotNone(delivery_receipts)
        self.assertTrue(callable(getattr(main, "compensate_pending_notifications", None)))

    def run_batch(self, today):
        with (
            patch.object(main, "acquire_collection_singleflight", return_value=Mock(acquired=True)),
            patch.object(main, "_shanghai_today", return_value=today),
            patch.object(main, "init_db"),
            patch.object(main, "_run_basket_sentinel_for_main"),
            patch.object(main, "build_collection_plan", side_effect=AssertionError("should skip collection")) as plan,
            patch.object(main, "collect_for_airport_matrix", side_effect=AssertionError("should skip API")) as collect,
            redirect_stdout(io.StringIO()) as out,
        ):
            result = main.run(sync_remote=False)
        return result, out.getvalue(), plan, collect

    def deliver(self, method, recipient=TO):
        return main._deliver_notification(sub_for(method, recipient), ROUTE, {"analysis_result": {}})

    def event(self):
        obj = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(obj["schema_version"], "delivery_receipts_v1")
        return obj["events"][-1]

    def assert_channel(self, channel, status, compensation):
        row = self.event()["channels"][channel]
        self.assertEqual((row["status"], row["compensation_state"]), (status, compensation))
        return row

    def transport_environment(self):
        return patch.dict(os.environ, {
            "NO_LIVE_API": "0", "SMTP_USER": SMTP_USER, "SMTP_PASS": SMTP_PASS,
            "PUSHPLUS_TOKEN": PUSH_TOKEN, "SMTP_PROVIDER": "qq",
        })

    def test_g01_preflight_skips_expired_outbound_flexible_and_sameday_roundtrips_while_preserving_supported_cases(self):
        for entry, today in scenarios():
            for container in (None, "hard_constraints", "constraints", "basic"):
                sub = entry if container is None else {container: entry}
                result = evaluate_subscription_preflight(sub, today=today)
                self.assertIs(result["skip"], True)
                self.assertEqual(result["reason_code"], REASON)
                self.assertIsInstance(result["latest_date"], date)
                self.subscriptions.write_text(json.dumps([sub]), encoding="utf-8")
                self.assertEqual(list_expired(self.subscriptions, today=today)[0]["latest_date"],
                                 result["latest_date"].isoformat())
        first = scenarios()[0][0]
        for good, today, code in (
            ({**first, "date_flexibility": 0}, date(2026, 8, 15), ""),
            ({**first, "round_trip": False}, date(2026, 8, 12), ""),
            (first, date(2026, 8, 10), ""),
            (first, date(2026, 8, 25), "expired"),
        ):
            result = evaluate_subscription_preflight(good, today=today)
            self.assertEqual(result["reason_code"], code)
            self.assertIs(result["skip"], bool(code))

    def test_g02_batch_run_skips_unsupported_expired_outbound_roundtrips_before_collection_plan_and_api_calls(self):
        first, second, same = [s for s, _ in scenarios()]
        all_three = [first, second, same]
        self.subscriptions.write_text(json.dumps(all_three), encoding="utf-8")
        result, log, plan, collect = self.run_batch(date(2026, 8, 16))
        self.assertEqual(tuple(result.get(k) for k in ("status", "checked", "skipped", "failed", "exceptions")),
                         ("ok", 3, 3, 0, 0))
        self.assertEqual(log.count("结果=跳过"), 3)
        self.assertIn("[订阅前置校验] 本轮检查=3 跳过=3", log)
        plan.assert_not_called()
        collect.assert_not_called()

    def test_g03_both_channel_partial_failure_records_receipt_and_compensates_only_failed_pushplus_idempotently(self):
        self.assert_available()
        self.subscriptions.write_text(json.dumps([sub_for("both")]), encoding="utf-8")
        for render_failure in (False, True):
            self.receipt.unlink(missing_ok=True)
            self.persist.reset_mock()
            with (self.transport_environment(), patch.object(main, "send_email", return_value=True),
                  patch.object(notifier.httpx, "post", return_value=Mock(text="{}", **{"json.return_value": {"code": 503}})) as post):
                main.render_pushplus_sections.side_effect = RuntimeError("render failed") if render_failure else None
                self.assertIs(self.deliver("both"), True)
                self.assertEqual(post.call_count, 0 if render_failure else 1)
            main.render_pushplus_sections.side_effect = None
            self.persist.assert_called_once()
            self.assertTrue(self.event()["snapshot_persisted"])
            self.assert_channel("email", "accepted", "none")
            self.assert_channel("pushplus", "not_attempted" if render_failure else "rejected", "pending")
            self.persist.reset_mock()
            with (self.transport_environment(), patch.object(main, "send_email") as mail,
                  patch.object(main, "send", wraps=notifier.send) as push,
                  patch.object(notifier.httpx, "post", return_value=Mock(text="{}", **{"json.return_value": {"code": 200}}))):
                self.assertEqual(main.compensate_pending_notifications()["compensated"], 1)
                push.assert_called_once()
                mail.assert_not_called()
                self.persist.assert_not_called()
                self.assert_channel("pushplus", "accepted", "compensated")
                push.reset_mock()
                main.compensate_pending_notifications()
                push.assert_not_called()
                mail.assert_not_called()

    def test_g04_mirror_email_compensation_single_channel_deferred_persist_and_page_only_exclusion(self):
        self.assert_available()
        with patch.object(main, "send_email", return_value=False), patch.object(main, "send", return_value=True):
            self.assertTrue(self.deliver("both", TO))
        self.assert_channel("email", "rejected", "pending")
        self.subscriptions.write_text(json.dumps([sub_for("both")]), encoding="utf-8")
        self.persist.reset_mock()
        with patch.object(main, "send_email", return_value=True) as email, patch.object(main, "send") as push:
            main.compensate_pending_notifications()
            self.assertEqual(email.call_args.args[0], TO)
            email.assert_called_once()
            push.assert_not_called()
            self.persist.assert_not_called()
        for method, attr in (("email", "send_email"), ("pushplus", "send")):
            self.receipt.unlink()
            self.persist.reset_mock()
            with patch.object(main, attr, return_value=False):
                self.assertIs(self.deliver(method), False)
            self.assert_channel(method, "rejected", "pending")
            self.assertFalse(self.event()["snapshot_persisted"])
            self.persist.assert_not_called()
            with patch.object(main, attr, return_value=True) as sender:
                self.assertEqual(main.compensate_pending_notifications()["compensated"], 1)
                sender.assert_called_once()
                self.persist.assert_called_once()
            self.assertTrue(self.event()["snapshot_persisted"])
        self.receipt.unlink()
        self.assertTrue(self.deliver("page_only"))
        self.assertFalse(self.receipt.exists())

    def test_g05_post_dispatch_timeout_unknown_blocks_auto_resend_and_never_leaks_secrets(self):
        self.assert_available()
        with self.transport_environment(), redirect_stdout(io.StringIO()) as out:
            for stage, error, unknown in (
                ("login", OSError(SMTP_PASS), False),
                ("sendmail", socket.timeout(SMTP_PASS), True),
                ("sendmail", smtplib.SMTPServerDisconnected(TO), True),
                ("sendmail", smtplib.SMTPDataError(554, SMTP_PASS.encode("utf-8")), False),
            ):
                self.receipt.unlink(missing_ok=True)
                server = Mock()
                getattr(server, stage).side_effect = error
                with patch.object(smtplib, "SMTP_SSL", return_value=server), patch.object(smtplib, "SMTP", return_value=server):
                    self.assertIs(self.deliver("email"), False)
                    self.assert_channel("email", "timeout_unknown" if unknown else "rejected",
                                        "manual_review_blocked" if unknown else "pending")
                    if unknown:
                        server.sendmail.reset_mock()
                        self.assertEqual(main.compensate_pending_notifications()["blocked"], 1)
                        server.sendmail.assert_not_called()
                for secret in (SMTP_USER, SMTP_PASS, PUSH_TOKEN):
                    self.assertNotIn(secret, self.receipt.read_text(encoding="utf-8"))
            connect_error = getattr(notifier.httpx, "ConnectError", None)
            if not isinstance(connect_error, type) or not issubclass(connect_error, BaseException):
                connect_error = type("ConnectError", (OSError,), {})
            read_timeout = getattr(notifier.httpx, "ReadTimeout", None)
            if not isinstance(read_timeout, type) or not issubclass(read_timeout, BaseException):
                read_timeout = type("ReadTimeout", (TimeoutError,), {})
            for side_effect, unknown in (
                (connect_error("fixture"), False),
                (read_timeout("fixture"), True),
                (None, True),
            ):
                self.receipt.unlink()
                with patch.object(notifier.httpx, "post", side_effect=side_effect, return_value=Mock(text="")) as post:
                    self.assertIs(self.deliver("pushplus"), False)
                    self.assert_channel("pushplus", "timeout_unknown" if unknown else "rejected",
                                        "manual_review_blocked" if unknown else "pending")
                    if unknown:
                        post.reset_mock()
                        self.assertEqual(main.compensate_pending_notifications()["blocked"], 1)
                        post.assert_not_called()
                for secret in (SMTP_USER, SMTP_PASS, PUSH_TOKEN):
                    self.assertNotIn(secret, self.receipt.read_text(encoding="utf-8"))
            for injected, status, compensation, reason in (
                (type("ConnectError", (OSError,), {}), "rejected", "pending", "pushplus_connect_failed"),
                (type("ReadTimeout", (TimeoutError,), {}), "timeout_unknown", "manual_review_blocked",
                 "pushplus_dispatch_interrupted"),
            ):
                self.receipt.unlink()
                post = Mock(side_effect=injected("fixture"))
                with patch.object(notifier, "httpx", types.SimpleNamespace(post=post)):
                    self.assertIs(self.deliver("pushplus"), False)
                post.assert_called_once()
                attempt = self.assert_channel("pushplus", status, compensation)
                self.assertEqual((attempt["reason_code"], attempt["error_type"]), (reason, injected.__name__))
            self.assertNotIn("AttributeError", out.getvalue())
        for secret in (SMTP_USER, SMTP_PASS, PUSH_TOKEN, TO):
            self.assertNotIn(secret, out.getvalue())

    def test_g06_scheduled_batch_hook_retry_cap_fault_isolation_and_runtime_backup_restore_roundtrip(self):
        self.assert_available()
        self.subscriptions.write_text(json.dumps([excursion(notification_goals={"method": "pushplus"})]), encoding="utf-8")
        with patch.object(main, "send", return_value=False):
            self.assertIs(self.deliver("pushplus"), False)
        with patch.object(main, "send", return_value=True) as push:
            result, _, _, _ = self.run_batch(date(2026, 8, 16))
            push.assert_called_once()
            self.assertEqual(result["status"], "ok")
            self.assert_channel("pushplus", "accepted", "compensated")
        good_receipt = self.event()
        self.receipt.write_text("{corrupt", encoding="utf-8")
        result, log, _, _ = self.run_batch(date(2026, 8, 16))
        self.assertEqual(result["status"], "ok")
        self.assertIn("[渠道补偿] 执行异常", log)
        self.receipt.unlink()
        with patch.object(main, "send", return_value=False) as push:
            self.assertIs(self.deliver("pushplus"), False)
            push.reset_mock()
            for _ in range(delivery_receipts.MAX_COMPENSATION_ATTEMPTS):
                main.compensate_pending_notifications()
            self.assertEqual(push.call_count, 3)
            self.assert_channel("pushplus", "rejected", "exhausted")
            main.compensate_pending_notifications()
            self.assertEqual(push.call_count, 3)

        from runtime_backup import create_runtime_backup
        from runtime_restore import restore_to_production

        project, data = _runtime_fixture(self.root / "origin")
        args = dict(project_root=project, data_root=data, permission_metadata_builder=_empty_permission_metadata)
        create_runtime_backup(output_dir=self.root / "absent-backup", **args)
        self.assertFalse((data / "delivery_receipts.json.lock").exists())
        event_bytes = json.dumps({"schema_version": "delivery_receipts_v1", "events": [good_receipt]}).encode("utf-8")
        (data / "delivery_receipts.json").write_bytes(event_bytes)
        backup = create_runtime_backup(output_dir=self.root / "present-backup", **args)
        with tarfile.open(backup["archive_path"], "r:gz", encoding="utf-8") as archive:
            self.assertEqual(archive.extractfile("state/delivery_receipts.json").read(), event_bytes)
            manifest = json.loads(archive.extractfile("manifest.json").read())
            item, = [f for f in manifest["files"] if f["path"] == "state/delivery_receipts.json"]
            self.assertEqual(item["validation"], "json_parsed")
        other, other_data = _runtime_fixture(self.root / "restore-target")
        restore_to_production(backup["archive_path"], checksum_path=backup["checksum_path"],
                              force_production=True, confirmation="RESTORE", project_root=other,
                              pre_restore_output_dir=self.root / "pre-restore", lock_path=self.root / "restore.lock",
                              permission_metadata_builder=_empty_permission_metadata)
        self.assertEqual((other_data / "delivery_receipts.json").read_bytes(), event_bytes)


class TestTrack4Guards(unittest.TestCase):
    def test_g07_protected_files_eof_ast_no_live_api_sqlite_registry_and_prior_guards_hold(self):
        import test_email_no_live_api_sink as email_sink
        import test_pushplus_no_live_api_sink as push_sink
        import test_sqlite_connection_lifecycle as sqlite_test
        from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
        from tests import test_r68_display_caliber_alignment_contracts as r68

        self.assertEqual(len(PROTECTED), 22)
        for name, expected in PROTECTED.items():
            blob = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(blob), hashlib.sha256(blob).hexdigest()), expected, name)
        eof = {"notifier.py": 18, "analyzer.py": 7, "main.py": 1, "email_notifier.py": 1,
               "subscription_preflight.py": 1, "runtime_backup.py": 1, "runtime_restore.py": 1}
        if (ROOT / "delivery_receipts.py").is_file():
            eof["delivery_receipts.py"] = 1
        for name, count in eof.items():
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, name)
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        funcs = {node.name: node for node in ast.parse(main_src).body if isinstance(node, ast.FunctionDef)}
        scopes = r55.SCOPES[("main.py", None)]
        self.assertEqual(len(scopes), 6)
        for name, expected in scopes.items():
            sha = hashlib.sha256(ast.get_source_segment(main_src, funcs[name]).encode("utf-8")).hexdigest()
            self.assertEqual(sha, expected, name)
        for path, name, expected in (
            ("notifier.py", "_format_comparison_details", "e0c5df786f5fcdf76914ce8b54864edf40d30981fdd881f0876461c483341e34"),
            ("email_notifier.py", "build_trend_png", "549275d9e305d49f0e904b5dfe269ecb795258c540232712394d96f63c6d6096"),
        ):
            text = (ROOT / path).read_text(encoding="utf-8")
            node, = (n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name)
            self.assertEqual(hashlib.sha256(ast.get_source_segment(text, node).encode("utf-8")).hexdigest(), expected, name)
        email_sink.EmailNoLiveApiSinkContractTest("test_scope_comment_and_first_business_statement_are_exact").debug()
        for name in ("test_gate_is_first_business_statement_and_branch_is_fixed",
                     "test_pushplus_network_gateway_call_graph_is_exact"):
            push_sink.PushPlusNoLiveStaticContractTest(name).debug()
        sqlite_test.SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry").debug()
        r68.TestTrack4Guards("test_g07_existing_byte_eof_ast_and_handoff_guards_hold").debug()
        r69.TestTrack4Guards("test_g07_protected_files_eof_ast_and_r68_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        r69.TestTrack4Guards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
