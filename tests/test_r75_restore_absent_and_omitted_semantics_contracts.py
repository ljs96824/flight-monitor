"""R75 contracts for production restore's three manifest states."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from api_usage import list_reconciliation_evidence
import runtime_backup as backup
import runtime_restore as restore
from scripts import runtime_backup as backup_cli
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture
from test_runtime_restore import _sidecar
from tests import test_r74_legacy_archive_production_restore_contracts as r74


ROOT = Path(__file__).resolve().parents[1]
PROTECTED = {
    **r74.PROTECTED,
    "tests/test_r74_legacy_archive_production_restore_contracts.py": (
        19600, "cef20e6ad00f66a3672d01b2c0f88310619009058f8ab92ef80b86ed44e2152a",
    ),
}
UUID = "01e40bc7-59ea-47fc-8332-d265cbf67c3c"
CONFLICT = "api_usage_conflict.log"
PAID_ROWS = [
    {"evidence_id": "fixture-paid-a", "source": "juhe", "status": "pending_reconciliation", "requests": 3},
    {"evidence_id": "fixture-paid-b", "source": "juhe", "status": "write_conflict", "requests": 5},
]
PAID = "".join(json.dumps(row) + "\n" for row in PAID_ROWS).encode("utf-8")
OLD = b'{"evidence_id":"fixture-old","status":"pending_reconciliation","requests":1}\n'
OPS = {
    "backup_status.json": b'{"fixture":"backup"}\n',
    "ops_alert_state.json": b'{"fixture":"ops"}\n',
    "monitor_stdout.log": b"local only\n",
}
OPTIONAL = {
    "payloads/keep.json": b'{"keep":1}\n',
    "logs/rounds/20261211.log": b"local round\n",
    "monitor.log": b"local monitor\n",
    "analysis_log.jsonl": b'{"local":"analysis"}\n',
    "notifications_log.txt": b"local notice\n",
}


class RestoreStateContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source, self.source_data = _runtime_fixture(self.root / "source")

    def must_succeed(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            self.fail(f"{fn.__name__} unexpectedly raised {type(exc).__name__}: {exc}")

    def assert_raises_exact(self, expected, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            self.assertIs(type(exc), expected, str(exc))
            return exc
        self.fail(f"{fn.__name__} did not raise {expected.__name__}")

    def make_backup(self, label, project, **options):
        return self.must_succeed(
            backup.create_runtime_backup, output_dir=self.root / f"{label}-backup",
            project_root=project, data_root=project / "data", strict=True,
            lock_path=self.root / f"{label}-backup.lock", permission_metadata_builder=_empty_permission_metadata,
            **options,
        )

    def source_archive(self, label, **options):
        return Path(self.make_backup(label, self.source, **options)["archive_path"])

    def restore_options(self, label, target, **options):
        return dict(force_production=True, confirmation="RESTORE", project_root=target,
                    pre_restore_output_dir=self.root / f"{label}-before", lock_path=self.root / f"{label}.lock",
                    permission_metadata_builder=_empty_permission_metadata, **options)

    def write(self, directory, rows):
        for name, raw in rows.items():
            r74._write(directory, name, raw)

    def changed_manifest(self, source, label, edit):
        with tarfile.open(source, "r:gz", encoding="utf-8") as archive:
            members = [(member, archive.extractfile(member).read() if member.isfile() else None)
                       for member in archive.getmembers()]
        output = self.root / f"{label}.tar.gz"
        with tarfile.open(output, "w:gz", encoding="utf-8") as archive:
            for member, raw in members:
                if member.name == "manifest.json":
                    manifest = json.loads(raw)
                    edit(manifest["files"])
                    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
                    member.size = len(raw)
                archive.addfile(member, None if raw is None else io.BytesIO(raw))
        _sidecar(output)
        return output

    def manifest_states(self, archive):
        with tarfile.open(archive, "r:gz", encoding="utf-8") as source:
            rows = json.load(source.extractfile("manifest.json"))["files"]
        return {row["source_rel"]: row["status"] for row in rows if not row["present"]}

    def assert_evicted(self, result, data, originals):
        for name, raw in originals.items():
            self.assertFalse((data / name).exists(), name)
            saved = Path(result["rollback_path"]) / name
            self.assertTrue(saved.is_file(), name)
            self.assertEqual(saved.read_bytes(), raw, name)

    def assert_preserved_conflict(self, result, before):
        path = result.get("preserved_conflict_log_path")
        self.assertIsInstance(path, str)
        copy = Path(path)
        self.assertEqual(copy.parent, before)
        self.assertRegex(copy.name, r"^pre-restore-api_usage_conflict-restore_[a-f0-9]+\.log$")
        self.assertEqual(copy.read_bytes(), PAID)
        self.assertEqual((Path(result["rollback_path"]) / CONFLICT).read_bytes(), PAID)
        self.assertEqual(result.get("preserved_conflict_log_sha256"), hashlib.sha256(PAID).hexdigest())
        self.assertEqual(list_reconciliation_evidence(copy), PAID_ROWS)

    def test_g01_absent_business_state_files_and_directories_evict_to_rollback_eliminating_cross_timestamp_hybrid_state(self):
        originals = {
            "delivery_receipts.json": b"{}\n", "low_price_notice_state.json": b"{}\n",
            "feedback.json": b"{}\n", "basket_state.json": b"{}\n", "basket_sentinel.json": b"{}\n",
            "signals_history.jsonl": b'{"signal":"later"}\n', "price_calendar/PVG-KIX.json": b"{}\n",
            f"pushed_plans/return_only/{UUID}.json": b'{"return":true}\n',
        }
        target, data = _runtime_fixture(self.root / "target")
        self.write(data, originals)
        archive = self.source_archive("g01")
        states = self.manifest_states(archive)
        for name in originals:
            self.assertEqual(states[name.split("/")[0]], "absent")
        result = self.must_succeed(restore.restore_to_production, archive, **self.restore_options("g01", target))
        self.assert_evicted(result, data, originals)
        self.assertFalse((data / "pushed_plans").exists())
        self.assertFalse((data / "price_calendar").exists())
        self.make_backup("g01-strict-after", target)

    def test_g02_omitted_by_config_and_local_ops_metadata_stay_untouched_while_enabled_absent_evidence_and_diagnostics_evict(self):
        business = {"delivery_receipts.json": b"{}\n"}
        for label, enabled in (("omit", False), ("enable", True)):
            archive = self.source_archive(
                label, include_payloads=enabled, round_log_days=7 if enabled else 0, include_diagnostics=enabled,
            )
            states = self.manifest_states(archive)
            for name in ("payloads", "logs/rounds", "monitor.log", "analysis_log.jsonl", "notifications_log.txt"):
                self.assertEqual(states[name], "absent" if enabled else "omitted_by_config")
            self.assertEqual(states["delivery_receipts.json"], "absent")
            target, data = _runtime_fixture(self.root / label)
            optional = OPTIONAL if not enabled else {
                "payloads/later.json": b"{}\n",
                "logs/rounds/20261211.log": b"later round\n", "monitor.log": b"later monitor\n",
            }
            self.write(data, {**business, **optional, **OPS})
            result = self.must_succeed(restore.restore_to_production, archive, **self.restore_options(label, target))
            self.assert_evicted(result, data, {**business, **(optional if enabled else {})})
            if enabled:
                self.assertFalse((data / "payloads").exists())
                self.assertFalse((data / "logs/rounds").exists())
            for name, raw in {**OPS, **({} if enabled else optional)}.items():
                self.assertEqual((data / name).read_bytes(), raw, name)
            self.assertIsNone(result["preserved_conflict_log_path"])
            self.assertIsNone(result["preserved_conflict_log_sha256"])

    def test_g03_pre_restore_paid_quota_conflict_log_is_durably_preserved_without_stray_lock_across_absent_present_and_forensic_modes(self):
        absent = self.source_archive("g03-empty")
        self.assertEqual(self.manifest_states(absent)[CONFLICT], "absent")
        self.write(self.source_data, {CONFLICT: OLD})
        captured = self.source_archive("g03-captured")
        for label in ("absent", "present", "forensic"):
            target, data = _runtime_fixture(self.root / label)
            self.write(data, {CONFLICT: PAID})
            if label == "forensic":
                self.write(data, {"delivery_receipts.json": b"{broken-ledger"})
            options = self.restore_options(label, target, forensic_pre_restore=label == "forensic")
            result = self.must_succeed(restore.restore_to_production, captured if label == "present" else absent, **options)
            if label == "present":
                self.assertEqual((data / CONFLICT).read_bytes(), OLD)
            else:
                self.assertFalse((data / CONFLICT).exists())
            self.assertTrue((data / (CONFLICT + ".lock")).is_file())
            self.assertFalse((options["pre_restore_output_dir"] / (CONFLICT + ".lock")).exists())
            before = options["pre_restore_output_dir"]
            self.assert_preserved_conflict(result, before)
            if label == "forensic":
                archive, = before.glob("flight-monitor-forensic-*.tar.gz")
                with tarfile.open(archive, "r:gz", encoding="utf-8") as snapshot:
                    self.assertEqual(snapshot.extractfile("raw_data/" + CONFLICT).read(), PAID)

    def test_g04_legacy_pre_r71_unlisted_and_statusless_manifests_evict_absent_business_state_while_preserving_ambiguous_optional_tiers(self):
        unlisted = {"low_price_notice_state.json", CONFLICT, "delivery_receipts.json"}
        statusless = {"feedback.json", "payloads", "monitor.log"}

        def edit(rows):
            rows[:] = [row for row in rows if row["source_rel"] not in unlisted]
            for row in rows:
                if row["source_rel"] in statusless:
                    self.assertFalse(row["present"])
                    del row["status"]
                    del row["entry_type"]

        source = self.source_archive("g04-start", include_payloads=False, include_diagnostics=False)
        archive = self.changed_manifest(source, "g04-legacy", edit)
        target, data = _runtime_fixture(self.root / "target")
        business = {name: PAID if name == CONFLICT else b"{}\n" for name in {*unlisted, "feedback.json"}}
        optional = {name: OPTIONAL[name] for name in ("payloads/keep.json", "monitor.log")}
        self.write(data, {**business, **optional})
        options = self.restore_options("g04", target)
        result = self.must_succeed(restore.restore_to_production, archive, **options)
        self.assert_evicted(result, data, business)
        self.assert_preserved_conflict(result, options["pre_restore_output_dir"])
        for name, raw in optional.items():
            self.assertEqual((data / name).read_bytes(), raw)

    def test_g05_malformed_or_contradictory_non_present_manifest_entries_fail_closed_before_pre_restore_backup(self):
        self.write(self.source_data, {"pushed_plans/verified.json": b"{}\n"})
        source = self.source_archive("g05")
        target, data = _runtime_fixture(self.root / "target")
        self.write(data, OPS)
        before = r74._files(data)
        cases = [
            (name, dict(source_rel=name, path=f"state/{i}.json"))
            for i, name in enumerate(("backup_status.json", "ops_alert_state.json", "monitor_stdout.log",
                                      "job.tmp", "../outside", "rogue.bin", "prices.db", "logs"))
        ]
        cases.extend([
            ("business-omitted", dict(status="omitted_by_config")),
            ("unknown-status", dict(status="bogus")),
            ("wrong-path", dict(path="state/other.json")),
            ("wrong-type", dict(entry_type="directory")),
            ("present-parent", dict(source_rel="pushed_plans/return_only", path="state/pushed_plans/return_only",
                                    entry_type="directory")),
            ("present-self", dict(source_rel="pushed_plans", path="state/pushed_plans", entry_type="directory")),
        ])
        for i, (case, updates) in enumerate(cases):
            label = f"g05-{i}"
            def edit(rows):
                row = dict(next(row for row in rows if row["source_rel"] == "feedback.json"))
                if "source_rel" not in updates:
                    rows.remove(row)
                rows.append({**row, **updates})
            archive = self.changed_manifest(source, label, edit)
            options = self.restore_options(label, target)
            with patch.object(restore, "create_runtime_backup", wraps=restore.create_runtime_backup) as prebackup:
                self.assert_raises_exact(restore.ManifestVerificationError, restore.restore_to_production, archive, **options)
                prebackup.assert_not_called()
            self.assertEqual(r74._files(data), before, case)
            self.assertEqual(list(options["pre_restore_output_dir"].glob("candidate-*")), [], case)

    def test_g06_mid_switch_post_switch_and_conflict_preservation_failures_roll_back_evicted_absent_items_atomically_under_held_locks_and_cli_roundtrips(self):
        archive = self.source_archive("g06", include_payloads=False)
        target, data = _runtime_fixture(self.root / "target")
        self.write(data, {
            "delivery_receipts.json": b'{"later":1}\n', "pushed_plans/old.json": b"{}\n",
            CONFLICT: PAID, "feedback.json": b"{}\n", "low_price_notice_state.json": b"{}\n",
            "payloads/keep.json": OPTIONAL["payloads/keep.json"], "ops_alert_state.json": OPS["ops_alert_state.json"],
        })
        for name in ("api_usage.json", "subscriptions.json", "feedback.json", "runtime_config.yaml",
                     "delivery_receipts.json", "low_price_notice_state.json", CONFLICT):
            (data / (name + ".lock")).write_bytes(b"\0")
        before = r74._files(data)
        depth, observed = 0, []
        real_lock, real_remove = restore.file_lock, restore._remove_path

        @contextmanager
        def tracked_lock(path):
            nonlocal depth
            with real_lock(path):
                depth += 1
                try:
                    yield
                finally:
                    depth -= 1

        def tracked_remove(path):
            observed.append(depth)
            return real_remove(path)

        for mode in ("mid", "stray", "optional", "ops", "preserve"):
            def switch_hook(_src, _dst, index):
                if index:
                    return
                for absent in ("delivery_receipts.json", "pushed_plans", CONFLICT):
                    self.assertFalse((data / absent).exists(), absent)
                if mode == "mid":
                    raise RuntimeError("mid-switch injection")
                if mode == "stray":
                    self.write(data, {"delivery_receipts.json": b'{"stray":true}\n'})
                if mode == "optional":
                    self.write(data, {"payloads/keep.json": b"{}\n", "payloads/new.json": b"{}\n"})
                if mode == "ops":
                    self.write(data, {"ops_alert_state.json": b"{}\n"})

            options = self.restore_options(mode, target, switch_hook=switch_hook)
            with patch.object(restore, "file_lock", side_effect=tracked_lock), patch.object(
                restore, "_remove_path", side_effect=tracked_remove,
            ):
                if mode == "preserve":
                    with patch.object(restore, "_preserve_pre_restore_conflict_log", create=True,
                                      side_effect=OSError("disk full")) as failed:
                        self.assert_raises_exact(OSError, restore.restore_to_production, archive, **options)
                        failed.assert_called_once()
                else:
                    expected = RuntimeError if mode == "mid" else restore.ManifestVerificationError
                    self.assert_raises_exact(expected, restore.restore_to_production, archive, **options)
            if mode in ("optional", "ops"):
                injected = ({"payloads/keep.json", "payloads/new.json"} if mode == "optional"
                            else {"ops_alert_state.json"})
                self.assertEqual(
                    {k: v for k, v in r74._files(data).items() if k not in injected},
                    {k: v for k, v in before.items() if k not in injected}, mode,
                )
                for name in injected:
                    if name in before:
                        self.write(data, {name: before[name]})
                    else:
                        (data / name).unlink(missing_ok=True)
            self.assertEqual(r74._files(data), before, mode)
            output = options["pre_restore_output_dir"]
            self.assertFalse(any(output.glob("candidate-*")))
            self.assertFalse(any(output.glob("*pre-restore-api_usage_conflict-*")))
        self.assertTrue(observed)
        self.assertTrue(all(value > 0 for value in observed), observed)

        def invoke(argv):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(backup_cli.main(argv), 0, err.getvalue())
            return json.loads(out.getvalue())

        with patch.dict(os.environ, {"COLLECTION_LOCK_PATH": str(self.root / "cli.lock")}):
            proof = str(self.root / "status-proof.json")
            result = invoke(["restore", "--archive", str(archive), "--force-production",
                             "--confirm-production-restore", "RESTORE", "--project-root", str(target),
                             "--pre-restore-output-dir", str(self.root / "cli-before"), "--backup-status", proof])
            self.assertEqual(result["status"], "restored_to_production")
            invoke(["create", "--project-root", str(target), "--output-dir",
                    str(self.root / "cli-after"), "--backup-status", proof])
        self.assertFalse((data / CONFLICT).exists())


class RestoreStateGuards(unittest.TestCase):
    def test_g07_untouched_27_protected_files_eof_sqlite_registry_and_prior_guards_hold(self):
        self.assertEqual(len(PROTECTED), 27)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name in ("runtime_restore.py", "runtime_backup.py"):
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), 1, name)
        r74.TestTrack4Guards("test_g07_untouched_protected_files_eof_sqlite_registry_and_prior_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        r74.TestTrack4Guards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
