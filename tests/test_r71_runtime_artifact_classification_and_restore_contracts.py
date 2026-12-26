"""Runtime-artifact classification, validation, and isolated restore contracts."""
from datetime import date
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
import unittest

import api_usage
from local_file_lock import file_lock
import runtime_backup as backup
import runtime_restore as restore
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture
from test_runtime_restore import _replace_archive_member, _sidecar


ROOT = Path(__file__).resolve().parents[1]
NOTICE = "low_price_notice_state.json"
CONFLICT = "api_usage_conflict.log"
TIMESTAMP = "2026-08-26T10:00:00Z"
NOTICE_BYTES = b'{"trip-r71":{"last_notice_at":"2026-08-26T09:30:00+08:00"}}\n'
CONFLICT_BYTES = (
    b'{"evidence_id":"r71-pending","status":"pending_reconciliation"}\n'
    b'{"evidence_id":"r71-conflict","status":"write_conflict"}\n'
)
TRANSIENTS = (
    "payloads/publish.tmp", "payloads/.fixture.json.partial-9f1a", "payloads/item.lock",
    "pushed_plans/item.lock", "pushed_plans/sub.json.bak", "pushed_plans/sub.json.bak.1",
    "price_calendar/PVG-KIX.json.tmp", "logs/rounds/20260826.log.tmp", "pushed_plans/.staging.tmp/nested.json",
)
LEGITIMATE = {
    "payloads/fixture.json": ("evidence", b'{"payload":true}\n'),
    "pushed_plans/sub.json": ("business_state", b'{"plan":true}\n'),
    "price_calendar/PVG-KIX.json": ("business_state", b'{"calendar":true}\n'),
    "logs/rounds/20260826.log": ("evidence", b"round fixture\n"),
}
PROTECTED = {
    "main.py": (196457, "ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26"),
    "analyzer.py": (583835, "c2fcf686f2eebc736cbd4e69338d413367f0b1d6c0c1756a96d26e1cfd498988"),
    "notifier.py": (678109, "11039470d364dada701884ddb9cb76f376b8803a7edf7c238d509c23b89a4190"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (28106, "e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "readonly_snapshot.py": (8707, "58b95b03e959352b0678383953848e78b4024e562e8b0828e36fcf6b73b49b94"),
    "backup_status.py": (16559, "87fb848baf81742b354576938207f40610462d90418f83a43581afa036c3921f"),
    "collection_singleflight.py": (12419, "58522eb952d72bddf858a51144544b74a9e177c4eb347884194417a8515100e9"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
    "scripts/runtime_backup.py": (12789, "01c5c85e95c1dcc09a53ea941f2252e0c68c6d3aa188f5cb4d2b41e14210ec64"),
    "scripts/runtime_restore.py": (5530, "7f85a2843b885ce54a52d583c4994c8d6b4b8400a17985146ae57ba938ab2df3"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "test_runtime_backup.py": (18462, "2336ed134ffdb2dbce38c3b0bb16904974b7f099d297066a9a8675e154e433c2"),
    "test_runtime_restore.py": (16947, "a5632f3051c830a18d819098f29ecd53bffd74cf4c87e895abf93747a9ad18e4"),
    "tests/test_r65_backup_sidecar_restore_forensic_contracts.py": (20303, "485a2c1bf23b80c31a0fac64bcd566e57c1145f065c551a3cd8af8815c50d8b6"),
    "tests/test_r70_flexible_return_preflight_and_channel_compensation_contracts.py": (25116, "bdd01d035187c561a6656a13341f12b781de4469735d535c71b9423526b64c15"),
}


def _write(data, relative, content):
    path = data / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _inventory(data):
    return {p.relative_to(data).as_posix(): p.read_bytes() for p in data.rglob("*") if p.is_file()}


def _manifest(bundle):
    return json.loads(bundle.extractfile("manifest.json").read())


class RuntimeArtifactContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project, self.data = _runtime_fixture(self.root / "source")

    def must_succeed(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (backup.RuntimeBackupError, restore.RuntimeRestoreError) as exc:
            self.fail(f"{fn.__name__} unexpectedly raised {type(exc).__name__}: {exc}")

    def assert_raises_exact(self, expected, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            if type(exc) is not expected:
                self.fail(f"{fn.__name__} raised {type(exc).__name__}, expected {expected.__name__}: {exc}")
            return exc
        self.fail(f"{fn.__name__} did not raise {expected.__name__}")

    def capture(self, name, *, forensic=False):
        return backup.create_runtime_backup(
            output_dir=self.root / name, project_root=self.project, data_root=self.data,
            generated_at=TIMESTAMP, lock_path=self.root / "source-singleflight.lock",
            permission_metadata_builder=_empty_permission_metadata, forensic=forensic,
        )

    def restore_isolated(self, archive, destination):
        return restore.restore_runtime_backup(
            archive["archive_path"], checksum_path=archive["checksum_path"],
            destination=self.root / destination,
        )

    def write_known(self):
        _write(self.data, NOTICE, NOTICE_BYTES)
        _write(self.data, CONFLICT, CONFLICT_BYTES)

    def test_g01_classification_precedence_new_business_artifacts_and_strict_unknown_fail_closed(self):
        spec = backup.RUNTIME_BACKUP_SPEC
        self.assertEqual(spec["version"], "runtime_backup_v2")
        self.assertEqual(spec["diagnostics"], ("monitor.log", "analysis_log.jsonl", "notifications_log.txt"))
        for name in (NOTICE, CONFLICT):
            self.assertIn(name, spec["business_state"])
            self.assertEqual(backup._classify(name), "business_state")
            self.assertEqual(backup._archive_path_for(name, "business_state"), f"state/{name}")
        for name in TRANSIENTS:
            self.assertEqual(backup._classify(name), "excluded", name)
            _write(self.data, name, b"transient")
        for name, (tier, contents) in LEGITIMATE.items():
            self.assertEqual(backup._classify(name), tier, name)
            _write(self.data, name, contents)
        scan = self.must_succeed(backup.scan_runtime_state, self.data, strict=True, today=date(2026, 8, 26))
        self.assertEqual(scan["unknown"], [])
        selected = {row.source_rel for row in scan["selected"]}
        self.assertTrue(set(LEGITIMATE) <= selected)
        self.assertFalse(set(TRANSIENTS) & selected)
        absent = {row["source_rel"]: row for row in scan["absent"]}
        for name in (NOTICE, CONFLICT):
            self.assertEqual((absent[name]["present"], absent[name]["status"], absent[name]["entry_type"]),
                             (False, "absent", "file"))
        unknown = ("rogue.log", "unclassified_daemon.log", "rogue.db-wal", "future_state.bin",
                   "unexpected_state.json", "logs/other.log", "unknown_dir/item.json")
        for name in unknown:
            self.assertIsNone(backup._classify(name), name)
            _write(self.data, name, b"unknown")
        exc = self.assert_raises_exact(backup.UnknownRuntimePathsError, backup.scan_runtime_state,
                                       self.data, strict=True, today=date(2026, 8, 26))
        for name in unknown:
            self.assertIn(name, str(exc))

    def test_g02_healthy_backup_and_isolated_restore_capture_both_artifacts_exclude_subdir_transients_and_avoid_stray_locks(self):
        self.must_succeed(self.capture, "without-artifacts")
        self.assertFalse((self.data / f"{NOTICE}.lock").exists())
        self.assertFalse((self.data / f"{CONFLICT}.lock").exists())
        self.write_known()
        for name, (_, contents) in LEGITIMATE.items():
            _write(self.data, name, contents)
        transient = (*TRANSIENTS, "payloads/.fixture.json.partial-1", "price_calendar/p.tmp")
        for name in transient:
            _write(self.data, name, b"transient")
        captured = self.must_succeed(self.capture, "with-artifacts")
        restored = self.must_succeed(self.restore_isolated, captured, "isolated")
        self.assertEqual(restored["status"], "verified")
        self.assertTrue((self.data / f"{CONFLICT}.lock").is_file())
        with tarfile.open(captured["archive_path"], "r:gz", encoding="utf-8") as bundle:
            names = set(bundle.getnames())
            files = {row["path"]: row for row in _manifest(bundle)["files"]}
            for name, validation, expected in ((NOTICE, "json_parsed", NOTICE_BYTES),
                                                (CONFLICT, "jsonl_parsed:2", CONFLICT_BYTES)):
                path = f"state/{name}"
                self.assertEqual(files[path]["validation"], validation)
                self.assertEqual(bundle.extractfile(path).read(), expected)
                self.assertEqual((Path(restored["path"]) / path).read_bytes(), expected)
            required = {"delivery/payloads/fixture.json", "state/pushed_plans/sub.json", "diagnostics/round_logs/20260826.log"}
            self.assertTrue(required <= names and required <= files.keys())
            for name in names | files.keys():
                for relative in transient:
                    self.assertNotIn(PurePosixPath(relative).name, name)
        pending = api_usage.list_reconciliation_evidence(Path(restored["path"]) / "state" / CONFLICT)
        self.assertEqual({row["evidence_id"] for row in pending}, {"r71-pending", "r71-conflict"})

    def test_g03_restore_to_production_roundtrips_both_artifacts_and_rolls_back_atomically_on_switch_failure(self):
        self.write_known()
        captured = self.must_succeed(self.capture, "source-archives")
        rehearsal = self.must_succeed(self.restore_isolated, captured, "candidate-map")
        production, data = _runtime_fixture(self.root / "production")
        old_notice = b'{"old":true}\n'
        old_conflicts = b'{"evidence_id":"old","status":"pending_reconciliation"}\n'
        _write(data, NOTICE, old_notice)
        _write(data, CONFLICT, old_conflicts)
        # Existing lock artifacts make the byte comparison include the lock files
        # that pre-restore backup and the switch reuse.
        for name in ("api_usage.json", "subscriptions.json", "feedback.json", "runtime_config.yaml", NOTICE, CONFLICT):
            with file_lock(data / name):
                pass
        before = _inventory(data)
        mappings = restore._production_mappings(Path(rehearsal["path"]), rehearsal["manifest"], data)
        self.assertTrue({NOTICE, CONFLICT} <= {destination.name for _, destination in mappings})
        observed = []

        def fail_last(_source, destination, index):
            observed.append(destination.name)
            if index == len(mappings) - 1:
                raise RuntimeError("injected switch failure")

        def switch(name, hook=None):
            return restore.restore_to_production(
                captured["archive_path"], checksum_path=captured["checksum_path"],
                force_production=True, confirmation="RESTORE", project_root=production,
                pre_restore_output_dir=self.root / name, lock_path=self.root / "restore-singleflight.lock",
                permission_metadata_builder=_empty_permission_metadata, switch_hook=hook,
            )

        exc = self.assert_raises_exact(RuntimeError, switch, "rollback-run", fail_last)
        self.assertEqual(str(exc), "injected switch failure")
        self.assertEqual(len(observed), len(mappings))
        self.assertEqual(_inventory(data), before)
        self.assertTrue((data / f"{CONFLICT}.lock").is_file())
        result = self.must_succeed(switch, "successful-run")
        self.assertEqual(result["status"], "restored_to_production")
        rollback = Path(result["rollback_path"])
        for name, old, new in ((NOTICE, old_notice, NOTICE_BYTES), (CONFLICT, old_conflicts, CONFLICT_BYTES)):
            self.assertEqual((data / name).read_bytes(), new)
            self.assertEqual((rollback / name).read_bytes(), old)
        self.assertTrue((data / f"{CONFLICT}.lock").is_file())

    def test_g04_biz04_corrupt_artifacts_block_healthy_backup_and_tampered_restore_while_forensic_preserves_raw_bytes(self):
        for i, (name, content) in enumerate((
            (NOTICE, b"{broken"), (NOTICE, b"[]"), (NOTICE, b"null"),
            (CONFLICT, b"{broken\n"), (CONFLICT, b"[1, 2]\n"), (CONFLICT, b"\xff\n"),
        )):
            _write(self.data, name, content)
            output = f"invalid-{i}"
            self.assert_raises_exact(backup.RuntimeStateValidationError, self.capture, output)
            self.assertEqual(list((self.root / output).rglob("*.tar.gz")), [])
            (self.data / name).unlink()
        invalid = {NOTICE: b"[]", CONFLICT: b"[1]\n"}
        for name, content in invalid.items():
            _write(self.data, name, content)
        forensic = self.must_succeed(self.capture, "forensic", forensic=True)
        self.assertEqual(forensic["status"], "forensic_preserved")
        self.assertIs(forensic["healthy_backup"], False)
        with tarfile.open(forensic["archive_path"], "r:gz", encoding="utf-8") as bundle:
            issues = {(row["path"], row["type"]) for row in _manifest(bundle)["forensic_issues"]}
            for name, content in invalid.items():
                self.assertEqual(bundle.extractfile(f"raw_data/{name}").read(), content)
                self.assertIn((name, "validation"), issues)
        self.write_known()
        healthy = self.must_succeed(self.capture, "healthy")
        for i, (name, content, remove_validation) in enumerate((
            (NOTICE, b"[]", False), (CONFLICT, b"[1]\n", False),
            (CONFLICT, b'{"evidence_id":"one"}\n', False), (CONFLICT, CONFLICT_BYTES, True),
        )):
            archive = self.root / f"tampered-{i}.tar.gz"
            shutil.copyfile(healthy["archive_path"], archive)
            with tarfile.open(archive, "r:gz", encoding="utf-8") as bundle:
                manifest = _manifest(bundle)
            path = f"state/{name}"
            item, = [row for row in manifest["files"] if row["path"] == path]
            item.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
            if remove_validation:
                del item["validation"]
            _replace_archive_member(archive, path, content)
            _replace_archive_member(archive, "manifest.json", json.dumps(manifest).encode("utf-8"))
            self.assert_raises_exact(restore.ManifestVerificationError, restore.restore_runtime_backup,
                                     archive, checksum_path=_sidecar(archive), destination=self.root / f"bad-restore-{i}")

    def test_g05_transient_only_configured_directories_and_orphan_lockfile_keep_manifest_and_restore_clean(self):
        for name in ("pushed_plans/item.lock", "price_calendar/temp.tmp", "payloads/publish.tmp", f"{NOTICE}.lock"):
            _write(self.data, name, b"\0")
        captured = self.must_succeed(self.capture, "transient-only")
        result = self.must_succeed(self.restore_isolated, captured, "empty-restored")
        restored = Path(result["path"])
        with tarfile.open(captured["archive_path"], "r:gz", encoding="utf-8") as bundle:
            self.assertFalse(any(n.endswith((".lock", ".tmp")) for n in bundle.getnames()))
            entries = {row["path"]: row for row in _manifest(bundle)["files"]}
        self.assertFalse(any(p.suffix in {".lock", ".tmp"} for p in restored.rglob("*") if p.is_file()))
        for name in ("state/pushed_plans", "state/price_calendar", "delivery/payloads"):
            self.assertEqual(entries[name]["entry_type"], "directory")
            self.assertTrue((restored / name).is_dir())
            self.assertEqual(list((restored / name).iterdir()), [])
        self.assertEqual((entries[f"state/{NOTICE}"]["present"], entries[f"state/{NOTICE}"]["status"]), (False, "absent"))
        self.must_succeed(restore.verify_restored_runtime, restored)

    def test_g06_single_source_candidate_path_matches_archive_path_across_all_recoverable_tiers_and_rejects_non_recoverable(self):
        restored = self.root / "candidate"
        for tier in ("required_core", "business_state", "evidence", "diagnostics"):
            for name in backup.RUNTIME_BACKUP_SPEC[tier]:
                self.assertEqual(self.must_succeed(restore._candidate_path, restored, name),
                                 restored / PurePosixPath(backup._archive_path_for(name, backup._classify(name))))
                self.assertTrue(self.must_succeed(restore._top_source_root, name))
        for name in ("monitor_stdout.log", "backup_status.json", "payloads/publish.tmp",
                     "pushed_plans/item.lock", "rogue.bin", "prices.db-wal"):
            self.assert_raises_exact(restore.ManifestVerificationError, restore._top_source_root, name)
            self.assert_raises_exact(restore.ManifestVerificationError, restore._candidate_path, restored, name)


class TestTrack4Guards(unittest.TestCase):
    def test_g07_protected_files_eof_sqlite_registry_and_prior_backup_guards_hold(self):
        import test_sqlite_connection_lifecycle as sqlite_guard
        from tests import test_r70_flexible_return_preflight_and_channel_compensation_contracts as r70

        self.assertEqual(len(PROTECTED), 22)
        for name, expected in PROTECTED.items():
            blob = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(blob), hashlib.sha256(blob).hexdigest()), expected, name)
        for name, count in {
            "notifier.py": 18, "analyzer.py": 7, "main.py": 1, "email_notifier.py": 1,
            "delivery_receipts.py": 1, "subscription_preflight.py": 1, "runtime_backup.py": 1, "runtime_restore.py": 1,
        }.items():
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, name)
        sqlite_guard.SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry").debug()
        r70.TestTrack4Guards("test_g07_protected_files_eof_ast_no_live_api_sqlite_registry_and_prior_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        from tests import test_r70_flexible_return_preflight_and_channel_compensation_contracts as r70

        r70.TestTrack4Guards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
