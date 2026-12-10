"""Positive runtime classification and exact backup/restore membership."""
import ast
from datetime import date
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from filename_utils import sanitize_filename
from plan_tracker import load_pushed_plans, save_pushed_plans
import runtime_backup as backup
import runtime_restore as restore
from subscription_identity import ensure_subscription_id
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture
from tests import test_r71_runtime_artifact_classification_and_restore_contracts as r71
from tests import test_r72_pre_restore_output_dir_prevalidation_contracts as r72


ROOT = Path(__file__).resolve().parents[1]
STAMP = "2026-12-10T12:00:00Z"
TODAY = date(2026, 12, 10)
PLAN_UUID = UUID("37d909ff-c2b4-45e2-8d27-a593483f682e")
OPS = "ops_alert_state.json"
PROTECTED = {
    **r71.PROTECTED,
    "tests/test_r71_runtime_artifact_classification_and_restore_contracts.py": (
        19134, "aebc0683f10a48923fced177f0d85dff86ba98330a03c2e660930ed854bee4a3",
    ),
}
ARCHIVE_ROOTS = {
    "pushed_plans": "state/pushed_plans",
    "price_calendar": "state/price_calendar",
    "payloads": "delivery/payloads",
    "logs/rounds": "diagnostics/round_logs",
}


def _write(root, name, content=b'{"synthetic":true}' + b"\n"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _files(base, folder=""):
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in (base / folder).rglob("*") if p.is_file()}


def _lf_meta(path):
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return len(raw), hashlib.sha256(raw).hexdigest()


class BusinessClassificationContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project, self.data = _runtime_fixture(self.root / "source")

    def must_succeed(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (backup.RuntimeBackupError, restore.RuntimeRestoreError) as exc:
            self.fail(f"{fn.__name__} unexpectedly raised {type(exc).__name__}: {exc}")

    def assert_raises_exact(self, expected_exc, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            if type(exc) is not expected_exc:
                self.fail(f"{fn.__name__}: expected {expected_exc.__name__}, got {type(exc).__name__}: {exc}")
            return exc
        self.fail(f"{fn.__name__} did not raise {expected_exc.__name__}")

    def capture_options(self, label, **kwargs):
        return dict(output_dir=self.root / f"{label}-bundle", project_root=self.project, data_root=self.data,
                    generated_at=STAMP, lock_path=self.root / f"{label}.lock", strict=True,
                    permission_metadata_builder=_empty_permission_metadata, **kwargs)

    def restore_options(self, archive, project, label, **kwargs):
        return dict(archive_path=archive["archive_path"], checksum_path=archive["checksum_path"],
                    force_production=True, confirmation="RESTORE", project_root=project,
                    pre_restore_output_dir=self.root / f"{label}-pre", lock_path=self.root / f"{label}-restore.lock",
                    permission_metadata_builder=_empty_permission_metadata, **kwargs)

    def roundtrip(self, label, expected, excluded=(), target_ops=None):
        inv = self.must_succeed(backup.scan_runtime_state, self.data, strict=True, today=TODAY)
        self.assertEqual(inv["unknown"], [])
        shortlisted = {item.source_rel for item in inv["selected"]}
        for name in excluded:
            self.assertEqual(inv["classified"].get(name), "excluded", name)
            self.assertNotIn(name, shortlisted)
        created = self.must_succeed(backup.create_runtime_backup, **self.capture_options(label))
        self.assertEqual(created["status"], "created")
        isolated = self.root / f"{label}-isolated"
        verified = self.must_succeed(restore.restore_runtime_backup, created["archive_path"],
                                     checksum_path=created["checksum_path"], destination=isolated)
        self.assertEqual(verified["status"], "verified")
        project, target = _runtime_fixture(self.root / f"{label}-target")
        for path, raw in (target_ops or {}).items():
            _write(target, path, raw)
        result = self.must_succeed(restore.restore_to_production, **self.restore_options(created, project, label))
        self.assertEqual(result["status"], "restored_to_production")
        with tarfile.open(created["archive_path"], "r:gz", encoding="utf-8") as archive:
            members = {member.name for member in archive.getmembers() if member.isfile()}
            manifest = {row["source_rel"]: row for row in verified["manifest"]["files"] if row["present"]}
            for folder, paths in expected.items():
                arch_root = ARCHIVE_ROOTS[folder]
                selected = {item.source_rel for item in inv["selected"]
                            if not item.is_directory and item.source_rel.startswith(folder + "/")}
                archive_files = {folder + "/" + name.removeprefix(arch_root + "/")
                                 for name in members if name.startswith(arch_root + "/")}
                restored_files = {folder + "/" + name.removeprefix(arch_root + "/")
                                  for name in _files(isolated, arch_root)}
                active = _files(target, folder)
                for stage, got in (("scan", selected), ("archive", archive_files), ("isolated", restored_files),
                                   ("active", set(active))):
                    self.assertEqual(got, set(paths), f"{folder}: {stage}")
                for name in paths:
                    archive_path = arch_root + "/" + name.removeprefix(folder + "/")
                    self.assertEqual(manifest[name]["path"], archive_path)
                    raw = (self.data / name).read_bytes()
                    self.assertEqual(archive.extractfile(archive_path).read(), raw)
                    self.assertEqual((isolated / archive_path).read_bytes(), raw)
                    self.assertEqual(active[name], raw)
        for name in excluded:
            self.assertNotIn(name, manifest)
            if name not in (target_ops or {}):
                self.assertFalse((target / name).exists(), name)
        for name, raw in (target_ops or {}).items():
            self.assertEqual((target / name).read_bytes(), raw)
        return target, isolated

    def test_g01_pushed_plans_five_boundary_identities_and_return_only_subdir_achieve_four_stage_set_and_byte_equality(self):
        expected, records = set(), []
        for relative, legacy_ids in (("pushed_plans", ("snapshot-legacy", "route_diff", "route.bak", "ln-705", None)),
                                     ("pushed_plans/return_only", (None, "route.bak"))):
            for n, previous in enumerate(legacy_ids):
                stable, _ = ensure_subscription_id({"id": previous} if previous else {}, id_factory=lambda: PLAN_UUID)
                record = save_pushed_plans(stable, [{"main_flight": {"flight_no": "MU5101", "price": 500 + n}}],
                                           data_dir=self.data / relative)
                self.assertTrue(record.get("last_pushed"))
                records.append((relative, stable, record))
                expected.add(f"{relative}/{sanitize_filename(stable)}.json")
        self.assertEqual(len(expected), 7)
        temporary = ("pushed_plans/item.lock", "pushed_plans/sub.json.bak", "pushed_plans/sub.json.bak.1",
                     "pushed_plans/return_only/item.lock", "pushed_plans/.staging.tmp/nested.json")
        for name in temporary:
            _write(self.data, name)
        target, _ = self.roundtrip("g01", {"pushed_plans": expected}, temporary)
        for relative, stable, record in records:
            self.assertEqual(load_pushed_plans(stable, target / relative), record)

    def test_g02_legacy_non_uuid_and_boundary_payloads_and_price_calendar_achieve_four_stage_equality(self):
        payloads = {f"payloads/{name}.json" for name in
                    ("0", "-_2026-10-01_2026-10-06", "PVG-KIX_2026-10-01_2026-10-06",
                     "snapshot-legacy", "route_diff", "route.bak")}
        calendar = {f"price_calendar/{name}.json" for name in
                    ("PVG-KIX", "SHA-PEK", "snapshot_route", "SHA-OSA_diff", "route.bak")}
        temporary = ("payloads/publish.tmp", "payloads/.fixture.json.partial-9f1a", "price_calendar/PVG-KIX.json.tmp")
        for name in sorted(payloads | calendar | set(temporary)):
            _write(self.data, name)
        self.roundtrip("g02", {"payloads": payloads, "price_calendar": calendar}, temporary)

    def test_g03_ops_alert_state_and_operational_or_interrupted_artifacts_exclude_cleanly_while_preserving_target_local_ops_state_and_forensic(self):
        operations = (
            OPS, f"{OPS}.lock", f"{OPS}.abcd1234.tmp", "ui-smoke-artifacts/ui-smoke.log",
            ".prices.db.restore-abcd1234", ".pushed_plans.restore-abcd1234/sub.json",
            ".runtime_config.yaml.tmp-abcd1234", "subscriptions.json.backup-20261210T120000",
            "subscriptions.json.bak.identity.20260817T234640", "subscriptions.json.bak.manual.20260818T161615",
            "pii_scrub_backups/20261210T120000/data/monitor.log", "snapshot_check.json",
            "copy_provenance_shanghai_osaka_diff.json", "logs/rounds/20261210.log.scrub.tmp",
            "subscriptions.json.abcd1234.restore.tmp",
        )
        for name in operations:
            _write(self.data, name)
        _write(self.data, "backup_status.json", b'{"source_local":true}\n')
        self.roundtrip("g03", {"logs/rounds": set()}, (*operations, "backup_status.json"),
                       target_ops={OPS: b'{"target_local":true}\n', "backup_status.json": b'{"target_proof":true}\n'})
        for label, raw in (("valid", b'{"source_local":true}\n'), ("invalid", b"{corrupt-ops")):
            _write(self.data, OPS, raw)
            with patch.object(backup, "file_lock", wraps=backup.file_lock) as file_lock:
                result = self.must_succeed(backup.create_runtime_backup,
                                           **self.capture_options(label, forensic=True))
            self.assertTrue(any(call.args == (self.data / OPS,) for call in file_lock.call_args_list))
            with tarfile.open(result["archive_path"], "r:gz", encoding="utf-8") as archive:
                self.assertEqual(archive.extractfile(f"raw_data/{OPS}").read(), raw)
                manifest = json.load(archive.extractfile("manifest.json"))
                self.assertFalse(manifest["healthy_backup"])
                issues = {(issue["path"], issue["type"]) for issue in manifest["forensic_issues"]}
                self.assertNotIn((OPS, "unclassified"), issues)
                self.assertEqual((OPS, "validation") in issues, label == "invalid")

    def test_g04_unknown_ambiguous_invalid_date_and_directory_masquerading_paths_fail_closed_in_strict_mode(self):
        cases = (
            "pushed_plans/notes.txt", "pushed_plans/.hidden.json", "pushed_plans/nested/sub.json",
            "pushed_plans/return_only/deeper/sub.json", "pushed_plans/return_only/.hidden.json",
            "pushed_plans/sub.json.bak.manual", "pushed_plans/masquerade.json/", "pushed_plans/return_only",
            "payloads/unexpected.bin", "payloads/nested/0.json", "price_calendar/readme.md",
            "logs/rounds/not_a_date.log", "logs/rounds/notes.txt", "logs/rounds/20260231.log", "logs/other.log",
            "rogue.bak.json", "rogue.db.bak.1", "rogue.db-wal", "rogue.log",
        )
        for n, bad in enumerate(cases):
            project, data = _runtime_fixture(self.root / f"bad-{n}")
            if bad.endswith("/"):
                (data / bad).mkdir(parents=True)
            else:
                _write(data, bad)
            before = _files(data)
            output, lock = self.root / f"out-{n}", self.root / f"bad-{n}.lock"
            for fn, options in (
                (backup.scan_runtime_state, dict(data_root=data, today=TODAY)),
                (backup.create_runtime_backup, dict(output_dir=output, project_root=project, data_root=data, lock_path=lock,
                                                    permission_metadata_builder=_empty_permission_metadata)),
            ):
                exc = self.assert_raises_exact(backup.UnknownRuntimePathsError, fn, strict=True, **options)
                self.assertIn(bad.rstrip("/"), str(exc))
            self.assertFalse(output.exists())
            self.assertFalse(lock.exists())
            self.assertEqual(_files(data), before)
        old = "logs/rounds/20260826.log"
        _write(self.data, old, b"historical\n")
        scan = self.must_succeed(backup.scan_runtime_state, self.data, strict=True, today=TODAY, round_log_days=7)
        self.assertEqual(scan["classified"][old], "evidence")
        self.assertNotIn(old, {item.source_rel for item in scan["selected"]})
        self.assertEqual(scan["unknown"], [])

    def test_g05_four_stage_defensive_assertions_reject_staging_drift_missing_candidate_mapping_and_corrupted_switch_with_rollback(self):
        selected = "pushed_plans/route.bak.json"
        _write(self.data, selected, b'{"replacement":true}\n')
        _write(self.data, "pushed_plans/regular.json")
        for label in ("extra", "missing"):
            def change_staging(staging):
                if label == "extra":
                    _write(staging, "state/pushed_plans/stray.json")
                else:
                    (staging / "state" / selected).unlink()

            options = self.capture_options(label, before_archive=change_staging)
            self.assert_raises_exact(backup.RuntimeStateValidationError, backup.create_runtime_backup, **options)
            self.assertEqual(list(options["output_dir"].glob("flight-monitor-*.tar.gz")), [])

        archive = self.must_succeed(backup.create_runtime_backup, **self.capture_options("g05"))
        project, target = _runtime_fixture(self.root / "g05-target")
        for name in ("api_usage.json", "subscriptions.json", "feedback.json", "runtime_config.yaml"):
            _write(target, f"{name}.lock", b"\0")
        _write(target, selected, b'{"original":true}\n')
        old = _files(target)
        real_extract = restore.restore_runtime_backup

        def extract_without_group(*args, **kwargs):
            result = real_extract(*args, **kwargs)
            group = Path(result["path"]) / "state" / "pushed_plans"
            (group / "route.bak.json").unlink()
            (group / "regular.json").unlink()
            group.rmdir()
            return result

        with patch.object(restore, "restore_runtime_backup", side_effect=extract_without_group), patch.object(
            restore, "create_runtime_backup", wraps=restore.create_runtime_backup,
        ) as prebackup:
            exc = self.assert_raises_exact(restore.ManifestVerificationError, restore.restore_to_production,
                                           **self.restore_options(archive, project, "missing-mapping"))
            self.assertIn("pushed_plans", str(exc))
            prebackup.assert_not_called()
        self.assertEqual(_files(target), old)
        self.assertEqual(list((self.root / "missing-mapping-pre").glob("candidate-*")), [])

        for label in ("tamper", "delete", "stray"):
            def switch_hook(_source, destination, _index):
                if destination == target / "pushed_plans":
                    if label == "tamper":
                        _write(target, selected, b'{"changed":true}\n')
                    elif label == "delete":
                        (target / selected).unlink()
                    else:
                        _write(target, "pushed_plans/stray.json")

            self.assert_raises_exact(restore.ManifestVerificationError, restore.restore_to_production,
                                     **self.restore_options(archive, project, label, switch_hook=switch_hook))
            self.assertEqual(_files(target), old, label)
            self.assertEqual(list((self.root / f"{label}-pre").glob("candidate-*")), [])

        isolated = self.root / "g05-isolated"
        verified = self.must_succeed(restore.restore_runtime_backup, archive["archive_path"], destination=isolated)
        original_files = verified["manifest"]["files"]
        for field in ("path", "source_rel", "entry_type"):
            files = [item.copy() for item in original_files]
            captured = [item for item in files if item.get("present") and item["entry_type"] == "file"]
            captured[0][field] = "directory" if field == "entry_type" else captured[1][field]
            (isolated / "manifest.json").write_text(
                json.dumps({**verified["manifest"], "files": files}), encoding="utf-8",
            )
            self.assert_raises_exact(restore.ManifestVerificationError, restore.verify_restored_runtime, isolated)

    def test_g06_live_structural_mirror_with_empty_or_populated_return_only_roundtrips_cleanly(self):
        plans = {"pushed_plans/42.json", "pushed_plans/PVG-KIX_2026-10-01_2026-10-06.json"}
        payloads = {"payloads/0.json", "payloads/PVG-KIX_2026-10-01_2026-10-06.json"}
        calendar = {"price_calendar/PVG-KIX.json"}
        logs = {"logs/rounds/20261209.log", "logs/rounds/20261210.log"}
        operational = ("snapshot_before.json", "subscriptions.json.bak.manual.20260818T161615", OPS,
                       "ui-smoke-artifacts/ui-smoke.log")
        for name in sorted(plans | payloads | calendar | logs | set(operational) | {"logs/rounds/20260826.log"}):
            _write(self.data, name)
        return_root = "pushed_plans/return_only"
        (self.data / return_root).mkdir()
        for populated in (False, True):
            expected_plans = plans.copy()
            if populated:
                plan = f"{return_root}/{PLAN_UUID}.json"
                _write(self.data, plan)
                expected_plans.add(plan)
            target, isolated = self.roundtrip(f"g06-{populated}", dict(pushed_plans=expected_plans,
                payloads=payloads, price_calendar=calendar, **{"logs/rounds": logs}), operational)
            for root in (target, isolated / "state"):
                self.assertTrue((root / return_root).is_dir())
                self.assertEqual(len(list((root / return_root).iterdir())), int(populated))
            self.assertFalse((target / "logs/rounds/20260826.log").exists())


class TestTrack4Guards(unittest.TestCase):
    def test_g07_untouched_protected_files_l3_r72_migration_boundary_eof_and_prior_guards_hold(self):
        self.assertEqual(len(PROTECTED), 23)
        for name, expected in PROTECTED.items():
            self.assertEqual(_lf_meta(ROOT / name), expected, name)
        self.assertEqual(set(r72.PROTECTED), {*PROTECTED, "runtime_backup.py"})
        self.assertEqual({name: row for name, row in r72.PROTECTED.items() if name != "runtime_backup.py"}, PROTECTED)
        self.assertEqual(r72.PROTECTED["runtime_backup.py"], _lf_meta(ROOT / "runtime_backup.py"))
        r72_path = Path(r72.__file__)
        tree = ast.parse(r72_path.read_bytes(), filename=str(r72_path))
        contracts, = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RestoreOutputContracts"]
        self.assertEqual([node.name for node in contracts.body
                          if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")], [
            "test_g01_normal_restore_rejects_pre_restore_output_inside_data_root_before_candidate_extraction_and_keeps_strict_backup_green",
            "test_g02_normal_restore_rejects_pre_restore_output_inside_project_root_with_zero_filesystem_or_singleflight_side_effects",
            "test_g03_relative_pre_restore_output_dir_is_rejected_upfront_in_both_normal_and_forensic_modes",
            "test_g04_symlink_or_junction_resolving_into_project_or_data_is_rejected_before_candidate_extraction",
            "test_g05_cli_production_restore_rejects_invalid_pre_restore_output_dir_with_zero_candidate_residue_and_redacted_forensic_stderr",
            "test_g06_biz04_corrupt_business_ledger_blocks_normal_restore_without_candidate_leak_while_forensic_pre_restore_recovers",
        ])
        for path in (ROOT / "runtime_backup.py", ROOT / "runtime_restore.py", r72_path):
            text = path.read_text(encoding="utf-8")
            self.assertEqual(len(text)-len(text.rstrip("\n")), 1, path.name)
        r72.TestTrack4Guards("test_g07_protected_files_eof_sqlite_registry_and_r71_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        r72.TestTrack4Guards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
