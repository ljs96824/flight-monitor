"""R77: audit log serialization, complete writes and recovery boundaries."""

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import yaml

import api_usage as usage
import runtime_backup as backup
import runtime_restore as restore
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture


ROOT = Path(__file__).resolve().parents[1]
CONFLICT = "api_usage_conflict.log"
LEDGER = "api_usage.json"
PROTECTED = {
    "main.py": (196457, "ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26"),
    "analyzer.py": (583835, "c2fcf686f2eebc736cbd4e69338d413367f0b1d6c0c1756a96d26e1cfd498988"),
    "notifier.py": (678109, "11039470d364dada701884ddb9cb76f376b8803a7edf7c238d509c23b89a4190"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (28106, "e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "readonly_snapshot.py": (8707, "58b95b03e959352b0678383953848e78b4024e562e8b0828e36fcf6b73b49b94"),
    "backup_status.py": (16559, "87fb848baf81742b354576938207f40610462d90418f83a43581afa036c3921f"),
    "collection_singleflight.py": (12419, "58522eb952d72bddf858a51144544b74a9e177c4eb347884194417a8515100e9"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "quota_policy.py": (8899, "ae50bb4bc56079044f94ccc95880e299fd363e6a0db885f8f3d53f6f5bc997aa"),
    "collection_plan.py": (40824, "855215c759e4d93145ef0f82dd6d4895faeedc3bd50e3806920c5aa85c897f82"),
    "basket_collect.py": (40997, "9cf7a3b99e75cae4d6dc7438ef59fb4fe2592b51c2ec1b32d73cd9d56539a231"),
    "request_cache.py": (53260, "9be193cf38f23c2ee507d9e9a40a3b0d8a7f782cbcb807662b1f4423d8ece3a3"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
    "scripts/runtime_backup.py": (12789, "01c5c85e95c1dcc09a53ea941f2252e0c68c6d3aa188f5cb4d2b41e14210ec64"),
    "scripts/runtime_restore.py": (5530, "7f85a2843b885ce54a52d583c4994c8d6b4b8400a17985146ae57ba938ab2df3"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "test_runtime_backup.py": (18462, "2336ed134ffdb2dbce38c3b0bb16904974b7f099d297066a9a8675e154e433c2"),
    "test_runtime_restore.py": (16947, "a5632f3051c830a18d819098f29ecd53bffd74cf4c87e895abf93747a9ad18e4"),
    "tests/test_r65_backup_sidecar_restore_forensic_contracts.py": (20303, "485a2c1bf23b80c31a0fac64bcd566e57c1145f065c551a3cd8af8815c50d8b6"),
}


def _lf_meta(path):
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return len(raw), hashlib.sha256(raw).hexdigest()


@contextmanager
def _trace_locks(module):
    original = module.file_lock
    acquired, held = [], []

    @contextmanager
    def trace(path, **kwargs):
        with original(path, **kwargs):
            acquired.append(path)
            held.append(path)
            try:
                yield
            finally:
                held.remove(path)

    with patch.object(module, "file_lock", trace):
        yield acquired, held


class ConflictLogContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project, self.data = _runtime_fixture(self.root)
        self.ledger = self.data / LEDGER
        self.ledger.unlink()
        usage.initialize_usage_ledger(self.ledger)
        self.audit = self.data / CONFLICT
        self.audit_lock = self.data / (CONFLICT + ".lock")
        self.enterContext(patch.dict(os.environ, {"COLLECTION_LOCK_PATH": str(self.root / "gate.lock")}))

    def must_succeed(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            self.fail(f"{fn.__name__} raised {type(exc).__name__}: {exc}")

    def assert_raises_exact(self, expected, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            self.assertIs(type(exc), expected, str(exc))
            return exc
        self.fail(f"{fn.__name__} did not raise {expected.__name__}")

    def record(self, label):
        return usage.record_actual_requests(
            {"juhe": 4}, path=self.ledger, round_id=label, conflict_log_path=self.audit,
            lock_timeout=0.02, lock_retries=0,
        )

    def conflict(self):
        with usage._usage_lock(self.ledger):
            self.record("退避")
        return self.must_succeed(usage.list_reconciliation_evidence, self.audit)

    def apply(self, row):
        result = self.must_succeed(
            usage.reconcile_usage_evidence, row["evidence_id"], action="apply",
            usage_path=self.ledger, conflict_log_path=self.audit,
        )
        self.assertEqual(result["status"], "reconciled")

    def capture(self, label, forensic=False):
        return backup.create_runtime_backup(
            project_root=self.project, data_root=self.data, output_dir=self.root / label,
            strict=True, forensic=forensic, permission_metadata_builder=_empty_permission_metadata,
            lock_path=self.root / "gate.lock",
        )

    def check_archive(self, result, count):
        self.assertEqual(result["status"], "created")
        with tarfile.open(result["archive_path"], "r:gz", encoding="utf-8") as bundle:
            manifest = json.loads(bundle.extractfile("manifest.json").read())
            raw = bundle.extractfile("state/" + CONFLICT).read()
            self.assertFalse(any(name.endswith(".lock") for name in bundle.getnames()))
        self.assertEqual(raw, self.audit.read_bytes())
        entries = [row for row in manifest["files"] if row["source_rel"] == CONFLICT]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["present"])
        self.assertEqual(entries[0]["validation"], f"jsonl_parsed:{count}")
        self.assertEqual(entries[0]["sha256"], hashlib.sha256(raw).hexdigest())

    def test_g01_dedicated_conflict_lock_prevents_main_lock_starvation_and_enforces_strict_lock_order(self):
        labels = [f"parallel-{i}" for i in range(4)]
        with ThreadPoolExecutor(max_workers=4) as pool, usage._usage_lock(self.ledger):
            pending = [pool.submit(self.record, label) for label in labels]
            for job in pending:
                self.assertEqual(self.must_succeed(job.result, timeout=5)["entries"], [])
            self.assertTrue(self.audit_lock.is_file())
            rows = self.must_succeed(usage.list_reconciliation_evidence, self.audit)
            self.assertCountEqual([row["round_id"] for row in rows], labels)
            self.assertEqual(backup._strict_jsonl(self.audit), len(labels))

        with _trace_locks(usage) as (order, held):
            self.apply(rows[0])
        self.assertEqual(order, [self.ledger, self.audit])
        self.assertEqual(held, [])

        # Keep both locks until the competing writer has timed out on the ledger.
        reading, appending = Event(), Event()
        find, append = usage._find_reconciliation_state, usage._append_conflict_audit

        def pause_read(*args):
            self.assertEqual(held, [self.ledger, self.audit])
            reading.set()
            self.assertTrue(appending.wait(5))
            return find(*args)

        def signal_append(**kwargs):
            appending.set()
            return append(**kwargs)

        with (
            _trace_locks(usage) as (order, held),
            patch.object(usage, "_find_reconciliation_state", pause_read),
            patch.object(usage, "_append_conflict_audit", signal_append),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            reconciliation = pool.submit(self.apply, rows[1])
            self.assertTrue(reading.wait(5))
            competing = pool.submit(self.record, "interleaved")
            reconciliation.result(timeout=6)
            competing.result(timeout=6)
        self.assertEqual(order, [self.ledger, self.audit, self.audit])
        self.assertEqual(backup._strict_jsonl(self.audit), 7)
        pending = usage.list_reconciliation_evidence(self.audit)
        self.assertCountEqual([r["round_id"] for r in pending], [r["round_id"] for r in rows[2:]] + ["interleaved"])
        posted = usage.load_usage_strict(self.ledger)["entries"]
        self.assertEqual([r["reconciliation_evidence_id"] for r in posted], [r["evidence_id"] for r in rows[:2]])
        self.assertEqual(sum(r["counts"]["juhe"] for r in posted + pending), 20)

    def test_g02_os_write_short_write_loop_and_partial_write_error_rollback_preserve_jsonl_integrity(self):
        write = os.write
        with patch("api_usage.os.write", side_effect=lambda fd, buf: write(fd, buf[:5])) as short:
            rows = self.conflict()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["round_id"], "退避")
            first = short.call_count
            self.assertGreater(first, 1)
            self.apply(rows[0])
            self.assertGreater(short.call_count, first + 1)
        self.assertEqual(backup._strict_jsonl(self.audit), 2)
        self.assertEqual(usage.list_reconciliation_evidence(self.audit), [])

        for failure in ("disk full", "zero"):
            before = self.audit.read_bytes()
            lengths = []

            def fail_after_prefix(fd, buf):
                lengths.append(len(buf))
                if len(lengths) == 1:
                    return write(fd, buf[:9])
                if failure == "disk full":
                    raise OSError("disk full")
                return 0

            with patch("api_usage.os.write", side_effect=fail_after_prefix), patch("api_usage.safe_log") as log:
                self.assertIs(usage._append_audit_row(self.audit, {"evidence_id": "rollback"}), False)
                log.assert_called_once()
                self.assertIn("[配额台账] 冲突审计失败", log.call_args.args[0])
                self.assertIn("disk full" if failure == "disk full" else "short write", log.call_args.args[0])
            self.assertEqual(lengths, [lengths[0], lengths[0] - 9])
            self.assertEqual(self.audit.read_bytes(), before)

    def test_g03_missing_trailing_newline_self_heals_before_append_while_corrupt_tail_still_blocks_healthy_backup(self):
        old = b'{"evidence_id":"old","status":"pending_reconciliation"}'
        for i, tail in enumerate((b"", b"\r")):
            self.audit.write_bytes(old + tail)
            rows = self.conflict()
            self.assertTrue(self.audit.read_bytes().startswith(old + tail + b"\n{"))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["evidence_id"], "old")
            self.apply(rows[1])
            self.assertEqual(usage.list_reconciliation_evidence(self.audit), rows[:1])
            self.check_archive(self.must_succeed(self.capture, f"healthy-{i}"), 3)

        broken = b'{"evidence_id":"broken"'
        self.audit.write_bytes(broken)
        with usage._usage_lock(self.ledger):
            self.record("after-corruption")
        raw = self.audit.read_bytes()
        self.assertEqual(len(raw.splitlines()), 2)
        self.assertEqual(raw.splitlines()[0], broken)
        self.assertEqual(json.loads(raw.splitlines()[1])["round_id"], "after-corruption")
        self.assert_raises_exact(backup.RuntimeStateValidationError, self.capture, "reject")
        result = self.must_succeed(self.capture, "preserve", forensic=True)
        self.assertEqual(result["status"], "forensic_preserved")
        with tarfile.open(result["archive_path"], "r:gz", encoding="utf-8") as bundle:
            self.assertEqual(bundle.extractfile("raw_data/" + CONFLICT).read(), raw)
            manifest = json.loads(bundle.extractfile("manifest.json").read())
        self.assertIn((CONFLICT, "validation"), {(r["path"], r["type"]) for r in manifest["forensic_issues"]})

    def test_g04_healthy_backup_decouples_sqlite_snapshot_hold_from_conflict_lock_and_captures_inflight_conflict_rows(self):
        self.assertEqual(self.capture("empty")["status"], "created")
        self.assertFalse(self.audit_lock.exists())
        snapshot, copy = backup.create_readonly_snapshot, backup._copy_item
        for initial in (0, 1):
            if initial:
                self.audit.write_bytes(b'{"old":true}\n')
            events = []

            def barrier(*args, **kwargs):
                self.assertIn(self.ledger, held)
                self.assertNotIn(self.audit, order)
                events.append("snapshot")
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(
                        usage.record_actual_requests, {"juhe": 4}, path=self.ledger,
                        round_id="inside-snapshot", lock_timeout=0.02, lock_retries=0,
                    )
                    self.assertEqual(future.result(timeout=2)["entries"], [])
                rows = usage.list_reconciliation_evidence(self.audit)
                self.assertEqual([r["round_id"] for r in rows], ["inside-snapshot"])
                result = snapshot(*args, **kwargs)
                events.append("finished")
                return result

            def check_copy(item, staging):
                if item.source_rel == CONFLICT:
                    self.assertIn(self.ledger, held)
                    self.assertIn(self.audit, held)
                    events.append("copy")
                return copy(item, staging)

            with (
                _trace_locks(backup) as (order, held),
                patch.object(backup, "create_readonly_snapshot", barrier),
                patch.object(backup, "_copy_item", check_copy),
            ):
                result = self.must_succeed(self.capture, f"snapshot-{initial}")
            self.assertEqual(events, ["snapshot", "finished", "copy"])
            self.assertEqual([p for p in order if p in (self.ledger, self.audit)], [self.ledger, self.audit])
            self.check_archive(result, initial + 1)

    def test_g05_production_restore_and_forensic_capture_lock_conflict_log_in_order_without_stray_locks(self):
        absent = self.capture("absent")["archive_path"]
        archived = b'{"archived":true}\n'
        paid = b'{"paid":true}\n'
        self.audit.write_bytes(archived)
        present = self.capture("present")["archive_path"]
        for label, archive, local in (
            ("local", absent, True), ("incoming", present, False),
            ("both", present, True), ("neither", absent, False),
        ):
            target, data = _runtime_fixture(self.root / label)
            if local:
                (data / CONFLICT).write_bytes(paid)
            before = self.root / (label + "-before")
            expected = [data / LEDGER]
            if local or archive == present:
                expected.append(data / CONFLICT)
            switched = []

            def inspect_switch(source, destination, index):
                switched.append(destination)
                self.assertEqual([p for p in held if p in (data / LEDGER, data / CONFLICT)], expected)

            with _trace_locks(restore) as (order, held):
                result = self.must_succeed(
                    restore.restore_to_production, archive, force_production=True, confirmation="RESTORE",
                    project_root=target, pre_restore_output_dir=before, switch_hook=inspect_switch,
                    lock_path=self.root / "gate.lock", permission_metadata_builder=_empty_permission_metadata,
                )
            self.assertTrue(switched)
            self.assertEqual([p for p in order if p in (data / LEDGER, data / CONFLICT)], expected)
            self.assertEqual((data / (CONFLICT + ".lock")).exists(), local or archive == present)
            self.assertFalse(list(before.rglob("*.lock")))
            copies = list(before.glob("pre-restore-api_usage_conflict-*.log"))
            self.assertEqual([p.read_bytes() for p in copies], [paid] if local else [])
            if local:
                self.assertEqual(Path(result["preserved_conflict_log_path"]), copies[0])
            if archive == present:
                self.assertEqual((data / CONFLICT).read_bytes(), archived)
            else:
                self.assertFalse((data / CONFLICT).exists())

        with _trace_locks(backup) as (order, held):
            self.assertEqual(self.capture("raw", forensic=True)["status"], "forensic_preserved")
        self.assertEqual([p for p in order if p in (self.ledger, self.audit)], [self.ledger, self.audit])
        self.audit_lock.unlink()
        outside = self.root / "outside"
        outside.write_bytes(b"sentinel")
        try:
            self.audit_lock.symlink_to(outside)
        except OSError:
            # Windows may disallow symlink creation without developer mode.
            original = Path.is_symlink
            self.enterContext(patch.object(Path, "is_symlink", lambda p: p == self.audit_lock or original(p)))
        self.assert_raises_exact(backup.RuntimeStateValidationError, self.capture, "linked", forensic=True)
        self.assertEqual(outside.read_bytes(), b"sentinel")

    def test_g06_ci_workflow_timeout_budget_and_cli_backup_restore_reconcile_roundtrip_hold(self):
        from scripts import reconcile_api_usage, runtime_backup

        jobs = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(jobs["tests"]["timeout-minutes"], 35)
        self.assertEqual(jobs["ui-smoke"]["timeout-minutes"], 20)
        self.audit.write_bytes(b'{"status":"reconciled","evidence_id":"old"}')
        write = os.write
        with patch("api_usage.os.write", side_effect=lambda fd, buf: write(fd, buf[:5])):
            rows = self.conflict()
        self.assertEqual(len(rows), 1)
        output = self.root / "archives"
        target, data = _runtime_fixture(self.root / "target")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(runtime_backup.main([
                "create", "--project-root", str(self.project), "--output-dir", str(output),
            ]), 0)
            archive, = output.glob("*.tar.gz")
            self.assertEqual(runtime_backup.main([
                "restore", "--force-production", "--confirm-production-restore", "RESTORE",
                "--archive", str(archive), "--project-root", str(target),
                "--pre-restore-output-dir", str(self.root / "before"),
            ]), 0)
            self.assertEqual((data / CONFLICT).read_bytes(), self.audit.read_bytes())
            self.assertEqual(reconcile_api_usage.main([
                "--usage-path", str(data / LEDGER), "apply", "--confirm", "APPLY",
                "--evidence-id", rows[0]["evidence_id"],
            ]), 0)
        self.assertIs(usage.usage_ledger_health(data / LEDGER)["healthy"], True)
        self.assertEqual(usage.load_usage_strict(data / LEDGER)["entries"][0]["counts"], {"juhe": 4})


class ConflictLogGuards(unittest.TestCase):
    def test_g07_untouched_24_protected_files_l3_migration_invariants_eof_sqlite_registry_and_prior_guards_hold(self):
        from test_sqlite_connection_lifecycle import SqliteConnectionLifecycleContractTest
        from tests import test_r69_budget_and_quota_display_exception_isolation_contracts as r69
        from tests import test_r70_flexible_return_preflight_and_channel_compensation_contracts as r70
        from tests import test_r71_runtime_artifact_classification_and_restore_contracts as r71
        from tests import test_r72_pre_restore_output_dir_prevalidation_contracts as r72
        from tests import test_r73_runtime_business_file_classification_contracts as r73
        from tests import test_r74_legacy_archive_production_restore_contracts as r74
        from tests import test_r75_restore_absent_and_omitted_semantics_contracts as r75
        from tests import test_r76_quota_config_validation_and_forensic_isolation_contracts as r76

        self.assertEqual(len(PROTECTED), 24)
        for name, expected in PROTECTED.items():
            self.assertEqual(_lf_meta(ROOT / name), expected, name)
        production = {"api_usage.py", "runtime_backup.py", "runtime_restore.py"}
        for name in production | {"config_loader.py"}:
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), 1, name)
        for module in (r69, r70, r71, r72, r73, r74, r75, r76):
            path = Path(module.__file__)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            groups = sorted(n.name.split("_")[1] for n in ast.walk(tree)
                            if isinstance(n, ast.FunctionDef) and n.name.startswith("test_g"))
            self.assertEqual(groups, [f"g{n:02d}" for n in range(1, 9)], path.name)
            for name, expected in module.PROTECTED.items():
                if name in production or name.startswith("tests/test_r7"):
                    self.assertEqual(_lf_meta(ROOT / name), expected, (path.name, name))
        SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry").debug()
        r76.QuotaGuards("test_g07_untouched_25_protected_files_l3_migration_invariants_eof_and_prior_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        from tests import test_r76_quota_config_validation_and_forensic_isolation_contracts as r76

        r76.QuotaGuards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
