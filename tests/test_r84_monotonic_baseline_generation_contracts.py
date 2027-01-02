"""R84: a transport receipt is not permission to rewind the comparison baseline."""
from contextlib import redirect_stdout
from contextvars import copy_context
from copy import deepcopy
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import delivery_receipts as receipts
import main
import plan_tracker
import storage
from runtime_backup import create_runtime_backup
from runtime_restore import restore_to_production
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture
from tests import test_r81_unbounded_budget_and_above_target_copy_contracts as r81
from tests import test_r83_compensation_fivefold_eligibility_contracts as r83


T0, T1, T2, T3 = (f"2026-12-19T00:00:0{i}Z" for i in range(4))
OLD = (1800, "MU501")
NEW = (1200, "NH960")
GOALS = {"method": "email", "email": "notify@example.invalid"}


def quote(offer, sub="SUB_1", phase="default"):
    price, number = offer
    route, day = ("KIX-PVG", "2027-03-07") if phase == "return_only" else ("PVG-KIX", "2027-03-01")
    return dict(
        route=route, subscription_id=sub, processing_phase=phase, current_price=price,
        snapshot=dict(route=route, depart_date=day, subscription_id=sub),
        recommended_plans=[dict(main_flight=dict(flight_no=number, price=price))],
    )


class MonotonicBaseline(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "delivery_receipts.json"
        self.subs = self.root / "subscriptions.json"
        self.subs.write_text(json.dumps([dict(id="SUB_1", notification_goals=GOALS)]), encoding="utf-8")
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1"))
        self.enterContext(receipts.retry_attempt())
        self.enterContext(patch.object(storage, "DB_PATH", self.root / "prices.db"))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", self.root / "pushed_plans"))
        self.enterContext(patch.object(main, "DELIVERY_RECEIPTS_PATH", self.path))
        self.enterContext(patch.object(main, "render_email", return_value=("subject", "body", {})))
        self.send = self.enterContext(patch.object(main, "send_email", return_value=True))

    def start(self, payload, stamp):
        context = copy_context()
        with patch.object(receipts, "timestamp", return_value=stamp):
            context.run(receipts.begin_attempt, payload, payload)
        return context

    def finish(self, context, payload, accepted=True, stamp=T3):
        sub = dict(id=payload["subscription_id"], notification_goals=GOALS)
        with patch.object(receipts, "timestamp", return_value=stamp):
            context.run(main._log_delivery_channels, sub, payload["route"], "email", accepted, None)
            if accepted:
                return context.run(main._persist_delivered_payload, payload, payload["route"])

    def deliver(self, payload, stamp, accepted=True):
        return self.finish(self.start(payload, stamp), payload, accepted, stamp)

    def compensate(self):
        with patch.object(receipts, "timestamp", return_value=T3):
            return main.compensate_pending_notifications(self.path, self.subs)

    def ledger(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def baselines(self, payload):
        keys = payload["snapshot"]
        last = storage.get_last_push_price(**keys)
        snap = storage.get_last_push_snapshot(**keys)
        plans = plan_tracker.DEFAULT_DATA_DIR
        if payload["processing_phase"] == "return_only":
            plans = plans / "return_only"
        saved = plan_tracker.load_pushed_plans(payload["subscription_id"], data_dir=plans)
        record = saved.get("last_pushed", {}).get("plan_a", {})
        price = payload["current_price"]
        flight = payload["recommended_plans"][0]["main_flight"]["flight_no"]
        self.assertEqual(((last or {}).get("price"), (snap or {}).get("price"),
                          record.get("price"), record.get("flight_no")), (price, price, price, flight))
        return last, snap, saved

    def test_g01_late_compensation_after_newer_settled_event_trimmed_updates_receipt_without_overwriting_three_baselines(self):
        a, b = quote(OLD), quote(NEW)
        self.deliver(a, T0, accepted=False)
        self.assertTrue(self.deliver(b, T1))
        before = self.baselines(b)
        ledger = self.ledger()
        pending, winner = ledger["events"]
        # 199 unrelated, manual-review-only receipts plus A fill the active queue.
        for i in range(199):
            other = deepcopy(pending)
            other.update(event_id=f"blocked-{i}", subscription_id=f"other-{i}", event_seq=i + 3)
            other["channels"]["email"].update(status="timeout_unknown", compensation_state="manual_review_blocked")
            ledger["events"].append(other)
        last = ledger["events"].pop()
        receipts.write_ledger(self.path, ledger)
        receipts.store_event(last, self.path)
        events = self.ledger()["events"]
        self.assertEqual(len(events), 200)
        self.assertNotIn(winner["event_id"], [e["event_id"] for e in events])
        summary = self.compensate()
        self.send.assert_called_once()
        current = self.ledger()
        event = current["events"][0]
        email = event["channels"]["email"]
        self.assertEqual((email["status"], email["compensation_state"]), ("accepted", "compensated"))
        self.assertEqual(before, self.baselines(b))
        self.assertIs(event["snapshot_persisted"], False)
        self.assertEqual((summary["compensated"], summary.get("stale_baseline_skipped")), (1, 1))
        self.assertEqual(current["baselines"]["SUB_1::default"]["event_id"], winner["event_id"])
        self.assertEqual(event["baseline_guard"], dict(
            outcome="skipped_stale_generation", scope="SUB_1::default", checked_at=T3,
            preserved_event_id=winner["event_id"], preserved_event_seq=winner["event_seq"],
            preserved_created_at=T1,
        ))

    def test_g02_out_of_order_initial_delivery_blocks_earlier_started_slow_attempt_across_and_within_same_second(self):
        for sub, later in (("SUB_1", T2), ("SUB_2", T1)):
            a, b = quote(OLD, sub), quote(NEW, sub)
            slow = self.start(a, T1)
            self.assertTrue(self.deliver(b, later))
            before = self.baselines(b)
            result = self.finish(slow, a)
            winner, stale = self.ledger()["events"][-2:]
            self.assertEqual(stale["channels"]["email"]["status"], "accepted")
            self.assertEqual(before, self.baselines(b))
            self.assertIs(result, False)
            self.assertIs(stale["snapshot_persisted"], False)
            self.assertEqual((stale["created_at"], stale["updated_at"]), (T1, T3))
            self.assertEqual(stale["origination_boot"], winner["origination_boot"])
            self.assertLess(stale["origination_seq"], winner["origination_seq"])
            self.assertGreater(stale["event_seq"], winner["event_seq"])
            self.assertEqual(stale["baseline_guard"]["preserved_event_id"], winner["event_id"])

    def test_g03_legacy_v1_ledger_without_baselines_key_still_protects_persisted_newer_event_and_validates_schema(self):
        a, b = quote(OLD), quote(NEW)
        slow = self.start(a, T0)
        self.assertTrue(self.deliver(b, T2))
        legacy = self.ledger()
        legacy.pop("baselines", None)
        winner, = legacy["events"]
        for field in ("origination_boot", "origination_seq", "baseline_guard"):
            winner.pop(field, None)
        self.assertIs(winner["snapshot_persisted"], True)
        receipts.write_ledger(self.path, legacy)
        before = self.baselines(b)
        self.finish(slow, a)
        self.assertEqual(before, self.baselines(b))
        self.assertEqual(self.ledger()["events"][-1]["baseline_guard"]["preserved_event_id"], winner["event_id"])
        for broken in ([], None, {"SUB_1::default": []}):
            receipts.write_ledger(self.path, dict(legacy, baselines=broken))
            with self.assertRaisesRegex(ValueError, "Unexpected delivery receipt ledger schema"):
                receipts.read_ledger(self.path)

    def test_g04_monotonic_forward_progression_allows_newer_compensation_to_advance_baseline_while_blocking_older(self):
        e0, e1, e2 = quote((2100, "MU503")), quote(OLD), quote((1500, "NH960"))
        slow = self.start(e0, T0)
        self.assertTrue(self.deliver(e1, T1))
        before = self.baselines(e1)
        self.finish(slow, e0)
        self.assertEqual(before, self.baselines(e1))
        self.deliver(e2, T2, accepted=False)
        self.assertEqual(before, self.baselines(e1))
        result = self.compensate()
        self.assertEqual((result["compensated"], result["stale_baseline_skipped"]), (1, 0))
        self.send.assert_called_once()
        self.baselines(e2)
        ledger = self.ledger()
        latest = ledger["events"][-1]
        self.assertIs(latest["snapshot_persisted"], True)
        self.assertEqual(latest["baseline_guard"], dict(outcome="advanced", scope="SUB_1::default", advanced_at=T3))
        self.assertEqual(ledger["baselines"]["SUB_1::default"]["event_id"], latest["event_id"])

    def test_g05_baseline_scope_isolates_other_subscriptions_and_return_only_phase_while_protecting_same_phase(self):
        old_return = quote(OLD, phase="return_only")
        new_return = quote(NEW, phase="return_only")
        other = quote((900, "NH962"), "SUB_2")
        normal = quote((1300, "MU502"))
        slow_return = self.start(old_return, T0)
        fast_return = self.start(new_return, T1)
        self.assertTrue(self.deliver(other, T2))
        self.assertTrue(self.deliver(normal, T2))
        self.assertTrue(self.finish(fast_return, new_return))
        before = self.baselines(new_return)
        self.finish(slow_return, old_return)
        self.assertEqual(before, self.baselines(new_return))
        self.baselines(normal)
        self.baselines(other)
        self.assertEqual(set(self.ledger()["baselines"]), {"SUB_1::default", "SUB_2::default", "SUB_1::return_only"})

    def test_g06_memory_mode_without_disk_receipt_enforces_monotonic_guard_isolated_by_storage_and_roundtrips_backup(self):
        a, b = quote(OLD), quote(NEW)
        with patch.object(main, "DELIVERY_RECEIPTS_PATH", main.DATA_DIR / "delivery_receipts.json"):
            self.assertIsNone(main._receipt_path_for_delivery())
            slow = self.start(a, T0)
            self.assertTrue(self.deliver(b, T2))
            before = self.baselines(b)
            self.finish(slow, a)
            self.assertEqual(before, self.baselines(b))
            with (patch.object(storage, "DB_PATH", self.root / "other.db"),
                  patch.object(plan_tracker, "DEFAULT_DATA_DIR", self.root / "other_plans")):
                self.assertTrue(self.deliver(a, T0))
                self.baselines(a)
            self.assertEqual(before, self.baselines(b))
        self.assertFalse(self.path.exists())
        self.assertTrue(self.deliver(b, T2))
        self.assertIs(self.deliver(a, T0), False)
        self.baselines(b)
        ledger = self.ledger()
        self.assertIn("SUB_1::default", ledger["baselines"])
        self.assertEqual(ledger["events"][-1]["baseline_guard"]["outcome"], "skipped_stale_generation")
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


class BaselineGuards(unittest.TestCase):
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
