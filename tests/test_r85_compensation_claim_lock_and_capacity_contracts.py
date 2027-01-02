"""R85: receipt ownership across dispatch, human review and retention pressure."""
from contextlib import redirect_stdout
from contextvars import copy_context
import io
import json
import logging
import threading
import unittest
from unittest.mock import patch

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import delivery_receipts as receipts
import main
from local_file_lock import FileLockTimeout, file_lock
from runtime_backup import create_runtime_backup
from runtime_restore import restore_to_production
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture
from tests import test_r81_unbounded_budget_and_above_target_copy_contracts as r81
from tests import test_r83_compensation_fivefold_eligibility_contracts as r83
from tests import test_r84_monotonic_baseline_generation_contracts as r84


class Interrupted(BaseException):
    pass


class DispatchClaims(unittest.TestCase):
    def setUp(self):
        # Share R84's isolated prices.db and pushed_plans without inheriting its tests.
        r84.MonotonicBaseline.setUp(self)
        self.push = self.enterContext(patch.object(main, "send", return_value=True))
        self.render = self.enterContext(patch.object(main, "render_pushplus_sections", return_value="body"))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def pending(self, method="email"):
        goals = dict(r84.GOALS, method=method, pushplus_token="sec123")
        sub = dict(id="SUB_1", notification_goals=goals)
        self.subs.write_text(json.dumps([sub]), encoding="utf-8")
        payload = r84.quote(r84.OLD)
        with patch.object(receipts, "timestamp", return_value=r84.T0):
            receipts.begin_attempt(payload, payload)
            main._log_delivery_channels(sub, payload["route"], method, False, False)
        return self.latest()["event_id"]

    def latest(self):
        return receipts.read_ledger(self.path)["events"][-1]

    def compensate(self):
        with patch.object(receipts, "timestamp", return_value=r84.T3):
            return main.compensate_pending_notifications(self.path, self.subs)

    def probe_lock(self, acquired):
        try:
            with file_lock(self.path, timeout=0.08):
                acquired.append(True)
        except FileLockTimeout:
            acquired.append(False)

    def test_g01_external_send_executes_outside_receipt_file_lock_with_persisted_claim_token(self):
        self.pending("both")
        claims, acquired = {}, []

        def observe(channel):
            claims[channel] = self.latest()["channels"][channel]
            probe = threading.Thread(target=self.probe_lock, args=(acquired,))
            probe.start()
            probe.join()
            return True

        self.send.side_effect = lambda *args, **kwargs: observe("email")
        self.push.side_effect = lambda *args, **kwargs: observe("pushplus")
        summary = self.compensate()
        self.send.assert_called_once()
        self.push.assert_called_once()
        self.assertEqual(acquired, [True, True], "transport raced a held receipt lock")
        self.assertEqual(summary["compensated"], 2)
        for channel in ("email", "pushplus"):
            claim = claims[channel]
            self.assertEqual((claim["status"], claim["compensation_state"], claim["reason_code"],
                              claim["compensation_attempts"]),
                             ("timeout_unknown", "manual_review_blocked", "compensation_in_progress", 1))
            self.assertIsInstance(claim.get("claim_attempt_id"), str)
            self.assertTrue(claim["claim_attempt_id"])
            self.assertTrue(claim.get("claimed_at"))
            final = self.latest()["channels"][channel]
            self.assertEqual((final["status"], final["compensation_state"]), ("accepted", "compensated"))
            self.assertEqual(final["last_attempt_id"], claim["claim_attempt_id"])
            self.assertNotIn("claim_attempt_id", final)
            self.assertNotIn("claimed_at", final)
        self.assertNotEqual(claims["email"]["claim_attempt_id"], claims["pushplus"]["claim_attempt_id"])

    def test_g02_concurrent_event_and_newer_baseline_appended_during_unlocked_send_are_preserved_and_sibling_channel_revalidates(self):
        old_id = self.pending("both")
        old = self.latest()
        self.assertFalse(old["snapshot_persisted"])
        self.assertEqual([c["compensation_state"] for c in old["channels"].values()], ["pending"] * 2)
        new = r84.quote(r84.NEW)
        outcomes = []

        def append_newer():
            try:
                with file_lock(self.path, timeout=0.08):
                    pass
                sub = dict(id="SUB_1", notification_goals=r84.GOALS)
                with patch.object(receipts, "timestamp", return_value=r84.T1):
                    receipts.begin_attempt(new, new)
                    main._log_delivery_channels(sub, new["route"], "email", True, None)
                    outcomes.append(main._persist_delivered_payload(new, new["route"]))
            except FileLockTimeout:
                outcomes.append(False)

        def send_old(*args, **kwargs):
            worker = threading.Thread(target=copy_context().run, args=(append_newer,))
            worker.start()
            worker.join()
            return True

        self.send.side_effect = send_old
        summary = self.compensate()
        self.assertEqual(outcomes, [True], "concurrent delivery could not persist during send")
        self.push.assert_not_called()
        ledger = receipts.read_ledger(self.path)
        self.assertEqual(len(ledger["events"]), 2)
        a, b = ledger["events"]
        self.assertEqual((a["event_id"], a["delivery_payload"]), (old_id, r84.quote(r84.OLD)))
        self.assertEqual(b["delivery_payload"], new)
        self.assertIs(b["snapshot_persisted"], True)
        self.assertEqual(ledger["baselines"]["SUB_1::default"]["event_id"], b["event_id"])
        email, push = a["channels"]["email"], a["channels"]["pushplus"]
        self.assertEqual((email["status"], email["compensation_state"]), ("accepted", "compensated"))
        self.assertIs(a["snapshot_persisted"], False)
        self.assertEqual(a["baseline_guard"]["outcome"], "skipped_stale_generation")
        self.assertEqual(summary["stale_baseline_skipped"], 1)
        self.assertEqual((push["compensation_state"], push["reason_code"], push["superseded_by_event_id"]),
                         ("superseded", "superseded_by_newer_event", b["event_id"]))
        r84.MonotonicBaseline.baselines(self, new)

    def test_g03_crash_or_unknown_outcome_keeps_g05_manual_review_blocked_while_pre_dispatch_render_error_preserves_g03_contract(self):
        for failure in (Interrupted, TimeoutError):
            self.pending()
            self.send.reset_mock()
            self.send.side_effect = failure("notify@example.invalid token=sec123")
            if failure is Interrupted:
                with self.assertRaises(Interrupted):
                    self.compensate()
            else:
                self.assertGreaterEqual(self.compensate()["blocked"], 1)
            state = self.latest()["channels"]["email"]
            self.assertEqual((state["status"], state["compensation_state"]),
                             ("timeout_unknown", "manual_review_blocked"))
            self.assertTrue(state.get("claim_attempt_id"))
            self.assertTrue(state.get("claimed_at"))
            raw = self.path.read_bytes()
            self.assertGreaterEqual(self.compensate()["blocked"], 1)
            self.assertEqual(raw, self.path.read_bytes())
            self.send.assert_called_once()
            for secret in ("notify@example.invalid", "sec123"):
                self.assertNotIn(secret, raw.decode("utf-8") + self.output.getvalue())

        self.pending("pushplus")
        self.render.side_effect = RuntimeError("render")
        for attempt in range(1, 4):
            summary = self.compensate()
            state = self.latest()["channels"]["pushplus"]
            self.assertEqual((state["status"], state["reason_code"], state["compensation_attempts"]),
                             ("not_attempted", "content_prepare_error", attempt))
            self.assertEqual(state["compensation_state"], "pending" if attempt < 3 else "exhausted")
            self.assertEqual(summary["still_pending" if attempt < 3 else "exhausted"], 1)
            self.assertEqual(self.render.call_count, attempt)
        self.assertEqual(self.compensate()["checked"], 0)
        self.assertEqual(self.render.call_count, 3)
        self.push.assert_not_called()

    def test_g04_cas_claim_attempt_id_prevents_late_inflight_worker_from_clobbering_manual_adjudication_and_exposes_audit_api(self):
        self.assertTrue(callable(getattr(receipts, "list_manual_review_claims", None)))
        self.assertTrue(callable(getattr(receipts, "resolve_manual_review_claim", None)))
        self.assertEqual(receipts.list_manual_review_claims(self.path), [])
        self.assertEqual(receipts.list_manual_review_claims(None), [])
        self.assertFalse(self.path.with_name(self.path.name + ".lock").exists())
        first = self.pending()
        observed = []

        def finish_late(*args, **kwargs):
            claim, = receipts.list_manual_review_claims(self.path)
            observed.append(claim)
            receipts.resolve_manual_review_claim(
                self.path, event_id=first, channel="email", resolution="cancel",
                expected_attempt_id=claim["claim_attempt_id"], operator_note="cancel notify@example.invalid token=sec123",
            )
            return True

        self.send.side_effect = finish_late
        with patch.object(main, "_persist_delivered_payload") as persist:
            summary = self.compensate()
            persist.assert_not_called()
        self.assertEqual(summary["claim_conflicts"], 1)
        claim, = observed
        self.assertTrue(claim["claim_attempt_id"])
        self.assertEqual((claim["event_id"], claim["channel"]), (first, "email"))
        self.assertEqual(set(claim), set(
            "event_id event_seq subscription_id subscription_label route channel created_at updated_at "
            "quote_observed_at status compensation_state compensation_attempts reason_code error_type "
            "claim_attempt_id claimed_at snapshot_persisted".split()
        ))
        event = self.latest()
        self.assertFalse(event["snapshot_persisted"])
        state = event["channels"]["email"]
        self.assertEqual((state["status"], state["compensation_state"], state["reason_code"]),
                         ("timeout_unknown", "cancelled", "manual_review_cancelled"))
        self.assertNotIn("claimed_at", state)
        self.assertNotIn("claim_attempt_id", state)
        resolution = state["manual_resolution"]
        self.assertEqual(resolution["previous_attempt_id"], claim["claim_attempt_id"])
        self.assertEqual(resolution["note"], "cancel <EMAIL> token=***")
        for secret in ("notify@example.invalid", "sec123"):
            self.assertNotIn(secret, self.path.read_text(encoding="utf-8"))

        for action in ("confirm_delivered", "requeue_pending"):
            event_id = self.pending()
            self.send.side_effect = [False, False, TimeoutError()]
            for _ in range(3):
                self.compensate()
            state = self.latest()["channels"]["email"]
            self.assertEqual(state["compensation_attempts"], 3)
            args = dict(event_id=event_id, channel="email", resolution=action)
            before = self.path.read_bytes()
            with self.assertRaisesRegex(ValueError, "Claim attempt_id mismatch"):
                receipts.resolve_manual_review_claim(self.path, expected_attempt_id="wrong", **args)
            self.assertEqual(self.path.read_bytes(), before)
            audit = receipts.resolve_manual_review_claim(self.path, expected_attempt_id=state["claim_attempt_id"], **args)
            resolved = self.latest()["channels"]["email"]
            self.assertEqual(audit["compensation_state"], resolved["compensation_state"])
            self.assertNotIn("claim_attempt_id", resolved)
            if action == "requeue_pending":
                self.assertEqual((resolved["status"], resolved["compensation_state"], resolved["compensation_attempts"]),
                                 ("rejected", "pending", 2))
                self.send.reset_mock(side_effect=True)
                self.assertEqual(self.compensate()["compensated"], 1)
                self.compensate()
                self.send.assert_called_once()
                resolved = self.latest()["channels"]["email"]
            self.assertEqual((resolved["status"], resolved["compensation_state"]), ("accepted", "compensated"))


def receipt(index, kind):
    blocked = kind == "blocked"
    event = receipts.new_event(
        dict(created_at=r84.T1, attempts={}, delivery_payload={}), subscription_id=f"trip-{index}",
        subscription_label="trip", route="PVG-KIX", method="email", recipient_email=r84.GOALS["email"],
        pushplus_title="test", email_sent=kind == "settled", pushplus_sent=None,
        aborted="TimeoutError" if blocked else None, error_channel="email" if blocked else None,
    )
    event["event_id"] = f"e-{index}"
    return event


class CapacityProtection(unittest.TestCase):
    def setUp(self):
        r84.MonotonicBaseline.setUp(self)
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def fill(self, path):
        for index in range(205):
            event = receipt(index, "pending" if index < 105 else "blocked")
            receipts.store_event(event, path, namespace="r85")

    def assertOverflow(self, ledger):
        self.assertEqual(len(ledger["events"]), 205)
        self.assertEqual([e["event_id"] for e in ledger["events"]], [f"e-{i}" for i in range(205)])
        cap = ledger["capacity_status"]
        self.assertIs(cap["overflow"], True)
        self.assertEqual((cap["state"], cap["active_count"], cap["pending_count"], cap["blocked_count"],
                          cap["settled_count"], cap["stored_count"], cap["overflow_count"], cap["max_stored_events"]),
                         ("active_overflow", 205, 105, 100, 0, 205, 5, 200))

    def test_g05_active_unresolved_events_above_200_are_never_silently_evicted_and_emit_explicit_capacity_alert(self):
        self.fill(self.path)
        ledger = receipts.read_ledger(self.path)
        self.assertOverflow(ledger)
        receipts.rebalance_ledger(ledger)
        prefix = "[渠道回执][容量告警] "
        alerts = [json.loads(line[len(prefix):]) for line in self.output.getvalue().splitlines()
                  if line.startswith(prefix)]
        self.assertEqual([a["active_count"] for a in alerts], list(range(201, 206)))
        self.assertTrue(all(a["retained_all_active"] is True for a in alerts))
        with patch.object(receipts, "_MEMORY_LEDGERS", {}), patch.object(receipts, "_RECENT", []):
            self.fill(None)
            memory = receipts._MEMORY_LEDGERS["r85"]
            self.assertOverflow(memory)
            self.assertEqual(receipts._RECENT, memory["events"])

    def test_g06_settled_events_rotate_at_200_preserving_watermarks_recovering_from_overflow_and_roundtripping_runtime_backup(self):
        winner = receipt("winner", "settled")
        winner["snapshot_persisted"] = True
        receipts.store_event(winner, self.path)
        for i in range(29):
            receipts.store_event(receipt(f"settled-{i}", "settled"), self.path)
        self.fill(self.path)
        ledger = receipts.read_ledger(self.path)
        self.assertOverflow(ledger)
        scope = receipts.baseline_scope_key(winner)
        self.assertEqual(ledger["baselines"][scope], receipts._watermark(winner, winner["updated_at"]))
        older = dict(winner, event_id="older", created_at=r84.T0, snapshot_persisted=False)
        self.assertFalse(receipts.evaluate_baseline_guard(ledger, older)["allowed"])

        project, data = _runtime_fixture(self.root / "origin")
        (data / self.path.name).write_bytes(self.path.read_bytes())
        backup = create_runtime_backup(project_root=project, data_root=data, output_dir=self.root / "archive",
                                       permission_metadata_builder=_empty_permission_metadata)
        target, restored = _runtime_fixture(self.root / "target")
        restore_to_production(backup["archive_path"], checksum_path=backup["checksum_path"],
                              force_production=True, confirmation="RESTORE", project_root=target,
                              pre_restore_output_dir=self.root / "pre-restore", lock_path=self.root / "restore.lock",
                              permission_metadata_builder=_empty_permission_metadata)
        self.assertEqual((restored / self.path.name).read_bytes(), self.path.read_bytes())
        self.assertEqual(receipts.read_ledger(restored / self.path.name), ledger)

        for event in ledger["events"][:20]:
            event["channels"]["email"].update(status="accepted", compensation_state="compensated")
        cap = receipts.rebalance_ledger(ledger)
        self.assertEqual((cap["state"], cap["active_count"], cap["settled_count"], cap["stored_count"]),
                         ("normal", 185, 15, 200))
        self.assertIs(cap["overflow"], False)
        self.assertEqual([e["event_id"] for e in ledger["events"]], [f"e-{i}" for i in range(5, 205)])
        self.assertFalse(receipts.evaluate_baseline_guard(ledger, older)["allowed"])
        for bad in ([], {"overflow": "bad"}, dict(cap, overflow=1), dict(cap, active_count=True), dict(cap, state="x")):
            receipts.write_ledger(self.path, dict(ledger, capacity_status=bad))
            with self.assertRaisesRegex(ValueError, "Unexpected delivery receipt ledger schema"):
                receipts.read_ledger(self.path)
        del ledger["capacity_status"]
        receipts.write_ledger(self.path, ledger)
        self.assertEqual(receipts.read_ledger(self.path), ledger)


class ReceiptGuards(unittest.TestCase):
    def test_g07_untouched_protected_modules_ast_locks_eof_and_no_live_api_sinks_hold(self):
        import ast
        from hashlib import sha256
        from pathlib import Path
        import test_email_no_live_api_sink as email_sink
        import test_pushplus_no_live_api_sink as push_sink
        import test_sqlite_connection_lifecycle as sqlite_test
        from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55

        root = Path(__file__).resolve().parents[1]
        for name in ("main.py", "delivery_receipts.py"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), 1, name)
        source = (root / "main.py").read_text(encoding="utf-8")
        nodes = {f.name: f for f in ast.parse(source).body if isinstance(f, ast.FunctionDef)}
        locks = r55.SCOPES[("main.py", None)]
        self.assertEqual(len(locks), 6)
        for name, expected in locks.items():
            segment = ast.get_source_segment(source, nodes[name])
            self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), expected, name)
        email_sink.EmailNoLiveApiSinkContractTest("test_scope_comment_and_first_business_statement_are_exact").debug()
        for name in ("test_gate_is_first_business_statement_and_branch_is_fixed",
                     "test_pushplus_network_gateway_call_graph_is_exact"):
            push_sink.PushPlusNoLiveStaticContractTest(name).debug()
        sqlite_test.SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry").debug()

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
        r81.PriceCopyGuards(
            "test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact"
        ).debug()
