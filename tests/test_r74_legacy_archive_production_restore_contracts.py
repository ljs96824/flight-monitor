"""R70-style archive verification and isolated production-restore contracts."""
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import runtime_backup as backup
import runtime_restore as restore
from scripts import runtime_backup as backup_cli, runtime_restore as restore_cli
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture, _write_sqlite
from test_runtime_restore import _sidecar
from tests.test_r65_backup_sidecar_restore_forensic_contracts import healthy_backup_locks, live_wal, read_database
from tests import test_r73_runtime_business_file_classification_contracts as r73


ROOT = Path(__file__).resolve().parents[1]
DB = "observations.sqlite3"
UUID = "37d909ff-c2b4-45e2-8d27-a593483f682e"
CORRUPT = b"{corrupt-ledger"
STAMP = "2026-12-10T12:00:00Z"
ROOT_TIERS = (("pushed_plans", "business_state"), ("price_calendar", "business_state"),
              ("payloads", "evidence"), ("logs/rounds", "evidence"))
PROTECTED = {
    **r73.PROTECTED,
    "runtime_backup.py": (46028, "ec6041ee746c4694454e924a2f790410ed5341b92d05af2f82b5b9b5aa5f25be"),
    "tests/test_r72_pre_restore_output_dir_prevalidation_contracts.py": (
        12088, "967ceb705d89e856e5e7b458199494af3e06e337a26f42221d698ba914e6ea6c",
    ),
    "tests/test_r73_runtime_business_file_classification_contracts.py": (
        21135, "6d4e0d191fcaa09fa6c88542c510e3d126877214724b2ff49ec8962453b1e4d8",
    ),
}


def _write(root, name, raw):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(raw)
    return p


def _files(root, prefix=""):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in (root / prefix).rglob("*") if p.is_file()}


def _entry(source, raw, *, archive_path=None, kind=None):
    default_kind = next((tier for root, tier in ROOT_TIERS if source.startswith(root + "/")), "business_state")
    kind = default_kind if kind is None else kind
    path = archive_path or backup._archive_path_for(source, default_kind)
    return dict(path=path, source_rel=source, kind=kind, required=False, present=True, status="captured",
                entry_type="directory" if raw is None else "file",
                bytes=0 if raw is None else len(raw),
                sha256=None if raw is None else hashlib.sha256(raw).hexdigest(),
                validation="json_parsed" if raw is not None and source.endswith(".json") else None)


class LegacyRestoreContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source, self.source_data = _runtime_fixture(self.root / "source")
        self.target, self.target_data = _runtime_fixture(self.root / "target")
        (self.source_data / DB).unlink()
        _write_sqlite(self.source_data / DB, "replacement")
        _write(self.source_data, "delivery_receipts.json", b"{}\n")
        base = self.must_succeed(backup.create_runtime_backup, output_dir=self.root / "base",
                                 project_root=self.source, data_root=self.source_data, generated_at=STAMP,
                                 lock_path=self.root / "source.lock", permission_metadata_builder=_empty_permission_metadata)
        with tarfile.open(base["archive_path"], "r:gz", encoding="utf-8") as archive:
            self.base_members = {entry.name: archive.extractfile(entry).read() if entry.isfile() else None
                                 for entry in archive.getmembers()}
        self.base_manifest = json.loads(self.base_members.pop("manifest.json"))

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
                self.fail(f"{fn.__name__}: expected {expected.__name__}, got {type(exc).__name__}: {exc}")
            return exc
        self.fail(f"{fn.__name__} did not raise {expected.__name__}")

    def archive(self, label, additional, *, overrides=None, unlisted=None):
        manifest = {**self.base_manifest, "files": [dict(row) for row in self.base_manifest["files"]]}
        members = dict(self.base_members)
        for row, raw in additional:
            path = row["path"]
            manifest["files"] = [old for old in manifest["files"] if old["present"]
                                 or not (path == old["path"] or path.startswith(old["path"] + "/"))]
            manifest["files"].append(row)
            members[path] = raw
        members["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        members.update(overrides or {})
        members.update(unlisted or {})
        file = self.root / f"{label}.tar.gz"
        with tarfile.open(file, "w:gz", encoding="utf-8") as archive:
            for name, raw in sorted(members.items()):
                member = tarfile.TarInfo(name)
                member.mode = 0o700 if raw is None else 0o600
                if raw is None:
                    member.type = tarfile.DIRTYPE
                    archive.addfile(member)
                else:
                    member.size = len(raw)
                    archive.addfile(member, io.BytesIO(raw))
        _sidecar(file)
        return file

    def legacy(self, label, files, **kwargs):
        return self.archive(label, [(_entry(name, raw), raw) for name, raw in files.items()], **kwargs)

    def options(self, label, **kwargs):
        return dict(force_production=True, confirmation="RESTORE", project_root=self.target,
                    pre_restore_output_dir=self.root / f"{label}-before", lock_path=self.root / f"{label}.lock",
                    permission_metadata_builder=_empty_permission_metadata, **kwargs)

    def assert_no_candidate(self, label):
        self.assertEqual(list((self.root / f"{label}-before").glob("candidate-*")), [])

    def reject_before_backup(self, label, archive, expected=restore.ManifestVerificationError):
        before = _files(self.target_data)
        with patch.object(restore, "create_runtime_backup", wraps=restore.create_runtime_backup) as prebackup:
            self.assert_raises_exact(expected, restore.restore_to_production, archive, **self.options(label))
            prebackup.assert_not_called()
        self.assert_no_candidate(label)
        self.assertEqual(_files(self.target_data), before)

    def assert_groups(self, expected):
        for root, _ in ROOT_TIERS:
            self.assertEqual(_files(self.target_data, root),
                             {name: raw for name, raw in expected.items() if name.startswith(root + "/")})

    def test_g01_r70_legacy_archive_with_managed_transients_and_valid_files_restores_cleanly_without_copytree_leak(self):
        ordinary = {
            "pushed_plans/ok.json": b'{"plan":1}\n',
            "pushed_plans/route.bak.json": b'{"plan":2}\n',
            f"pushed_plans/return_only/{UUID}.json": b'{"return":true}\n',
            "payloads/0.json": b"{}\n", "price_calendar/PVG-KIX.json": b"{}\n",
            "logs/rounds/20261210.log": b"verified historical round\n",
        }
        transient = {
            "pushed_plans/lock.tmp": b"historical lock\n", "pushed_plans/item.lock": b"\0",
            "pushed_plans/sub.json.bak": b"{}\n", "pushed_plans/sub.json.bak.1": b"{}\n",
            "pushed_plans/.sub.json.partial-9f1a": b"partial",
            "pushed_plans/.staging.tmp/nested.json": b"{}\n", "pushed_plans/return_only/item.lock": b"\0",
            "payloads/publish.tmp": b"temporary", "price_calendar/PVG-KIX.json.tmp": b"temporary",
            "logs/rounds/20261210.log.tmp": b"temporary",
        }
        generated = [(_entry(f"generated:{name}", b"replay metadata", archive_path=f"replay/{name}",
                             kind="replay_evidence"), b"replay metadata")
                     for name in ("tcurve_source.txt", "forecast_source.txt")]
        source = self.archive("mixed", [(_entry(name, raw), raw) for name, raw in {**ordinary, **transient}.items()]
                              + generated)
        verified = self.must_succeed(restore.restore_runtime_backup, source, destination=self.root / "isolated")
        self.assertEqual(verified["status"], "verified")
        for name, raw in transient.items():
            self.assertEqual((Path(verified["path"]) / _entry(name, raw)["path"]).read_bytes(), raw)
        old = "pushed_plans/old.json"
        _write(self.target_data, old, b'{"old":true}\n')
        result = self.must_succeed(restore.restore_to_production, source, **self.options("g01"))
        self.assertEqual(result["status"], "restored_to_production")
        self.assert_groups(ordinary)
        self.assertEqual((Path(result["rollback_path"]) / old).read_bytes(), b'{"old":true}\n')
        inventory = self.must_succeed(backup.scan_runtime_state, self.target_data, strict=True)
        self.assertEqual(inventory["unknown"], [])
        healthy = self.must_succeed(backup.create_runtime_backup, output_dir=self.root / "strict-after",
                                    project_root=self.target, data_root=self.target_data, strict=True,
                                    lock_path=self.root / "strict-after.lock",
                                    permission_metadata_builder=_empty_permission_metadata)
        self.assertEqual(healthy["status"], "created")

    def test_g02_transient_only_legacy_managed_directories_restore_to_empty_active_directories_and_preserve_rollback(self):
        archive = self.legacy("only-temporary", {
            "pushed_plans/lock.tmp": b"temporary", "pushed_plans/.staging.tmp": None,
            "price_calendar/p.tmp": b"temporary", "payloads/publish.tmp": b"temporary",
        })
        previous = ("pushed_plans/later.json", "price_calendar/PVG-KIX.json", "payloads/later.json")
        for path in previous:
            _write(self.target_data, path, b'{"later":true}\n')
        result = self.must_succeed(restore.restore_to_production, archive, **self.options("g02"))
        self.assertEqual(result["status"], "restored_to_production")
        for path in previous:
            self.assertEqual((Path(result["rollback_path"]) / path).read_bytes(), b'{"later":true}\n')
            folder = (self.target_data / path).parent
            self.assertTrue(folder.is_dir())
            self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(self.must_succeed(backup.scan_runtime_state, self.target_data, strict=True)["unknown"], [])

    def test_g03_original_archive_and_legacy_transient_hash_tampering_still_fail_before_filtering_while_intact_emergency_forensic_pre_restore_recovers(self):
        temporary = "pushed_plans/lock.tmp"
        package = {temporary: b"original temporary bytes", "pushed_plans/ok.json": b"{}\n"}
        bad_checksum = self.legacy("bad-checksum", package)
        Path(f"{bad_checksum}.sha256").write_text("0" * 64, encoding="ascii")
        self.reject_before_backup("bad-checksum", bad_checksum, restore.ArchiveChecksumMismatch)
        modified = self.legacy("modified-member", package, overrides={_entry(temporary, b"")["path"]: b"changed"})
        self.reject_before_backup("modified", modified)
        unlisted = self.legacy("unlisted-member", package, unlisted={"state/pushed_plans/unlisted.tmp": b"not registered"})
        self.reject_before_backup("unlisted", unlisted)
        for field, value in (("kind", "evidence"), ("archive_path", "delivery/payloads/lock.tmp")):
            row = _entry(temporary, b"temporary", **{field: value})
            self.reject_before_backup(field, self.archive(field, [(row, b"temporary")]))
        intact = self.legacy("emergency", package)
        _write(self.target_data, "delivery_receipts.json", CORRUPT)
        result = self.must_succeed(restore.restore_to_production, intact,
                                   **self.options("g03", forensic_pre_restore=True))
        self.assertEqual(result["status"], "restored_to_production")
        self.assert_groups({"pushed_plans/ok.json": b"{}\n"})
        self.assertEqual((self.target_data / "delivery_receipts.json").read_bytes(), b"{}\n")
        forensic = list((self.root / "g03-before").glob("flight-monitor-forensic-*.tar.gz"))
        self.assertEqual(len(forensic), 1)
        with tarfile.open(forensic[0], "r:gz", encoding="utf-8") as archive:
            self.assertEqual(archive.extractfile("raw_data/delivery_receipts.json").read(), CORRUPT)

    def test_g04_ambiguous_unrecognized_top_level_excluded_and_spoofed_generated_members_fail_closed_before_pre_restore_backup(self):
        rejected = (
            "pushed_plans/notes.txt", "pushed_plans/.hidden.json", "pushed_plans/nested/sub.json",
            "pushed_plans/return_only/deeper/sub.json", "pushed_plans/sub.json.bak.manual",
            "payloads/unexpected.bin", "payloads/nested/0.json", "price_calendar/readme.md",
            "logs/rounds/not_a_date.log", "logs/rounds/20260231.log", "backup_status.json",
            "ops_alert_state.json", "monitor_stdout.log", "prices.db-wal", "job.tmp", "rogue.bin",
        )
        for index, member in enumerate(rejected):
            label = f"g04-{index}"
            self.reject_before_backup(label, self.legacy(label, {member: b"{}\n"}))
        impostor = _entry("generated:sneaky_extra", b"fixture", archive_path="state/pushed_plans/sneaky.txt")
        self.reject_before_backup("g04-generated", self.archive("g04-generated", [(impostor, b"fixture")]))

    def test_g05_legacy_archive_mid_switch_failure_and_post_switch_drift_roll_back_atomically_under_held_json_locks(self):
        archive = self.legacy("rollback", {"pushed_plans/ok.json": b"{}\n", "pushed_plans/lock.tmp": b"temporary"})
        database = self.target_data / DB
        group = (DB, DB + "-wal", DB + "-shm")
        with closing(live_wal(database, "wal-before-restore")):
            sqlite_originals = {name: (self.target_data / name).read_bytes() for name in group}
        for name, raw in sqlite_originals.items():
            _write(self.target_data, name, raw)
        old = "pushed_plans/original.json"
        _write(self.target_data, old, b'{"original":true}\n')
        healthy_backup_locks(self.target_data)
        before = _files(self.target_data)
        # Match the R65 quiet-WAL contract: the pre-backup reads raw bytes, not the shared index.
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

        for label in ("interrupted", "lock.tmp", "stray.json"):
            def switch_hook(_src, dst, _index):
                if dst == self.target_data / "pushed_plans":
                    if label == "interrupted":
                        raise RuntimeError("injected mid-switch failure")
                    _write(dst, label, b"{}\n")

            with patch.object(restore, "file_lock", side_effect=tracked_lock), patch.object(
                restore, "_remove_path", side_effect=tracked_remove,
            ):
                self.assert_raises_exact(RuntimeError if label == "interrupted" else restore.ManifestVerificationError,
                                         restore.restore_to_production, archive,
                                         **self.options(label, switch_hook=switch_hook, forensic_pre_restore=True))
            self.assertEqual(_files(self.target_data), before)
            self.assert_no_candidate(label)
        self.assertTrue(observed)
        self.assertTrue(all(depth > 0 for depth in observed))
        result = self.must_succeed(restore.restore_to_production, archive,
                                   **self.options("g05", forensic_pre_restore=True))
        self.assertEqual(result["status"], "restored_to_production")
        for name, raw in sqlite_originals.items():
            self.assertEqual((Path(result["rollback_path"]) / name).read_bytes(), raw)
        self.assertFalse((self.target_data / (DB + "-wal")).exists())
        self.assertFalse((self.target_data / (DB + "-shm")).exists())
        self.assertEqual(read_database(database), ("ok", [("replacement",)]))
        self.assert_groups({"pushed_plans/ok.json": b"{}\n"})

    def test_g06_cli_force_production_restore_accepts_r70_legacy_archive_and_preserves_isolated_verify_contract(self):
        archive = str(self.legacy("cli", {"pushed_plans/ok.json": b"{}\n", "pushed_plans/lock.tmp": b"temporary"}))

        def invoke(fn, args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = fn(args)
            self.assertEqual(rc, 0, err.getvalue())
            return json.loads(out.getvalue())

        proof = str(self.root / "cli-status.json")
        with patch.dict(os.environ, {"COLLECTION_LOCK_PATH": str(self.root / "cli.lock")}):
            invoke(backup_cli.main, ["verify", "--archive", archive, "--backup-status", proof])
            invoke(restore_cli.main, ["--archive", archive, "--backup-status", proof])
            result = invoke(backup_cli.main, [
                "restore", "--archive", archive, "--force-production", "--confirm-production-restore", "RESTORE",
                "--project-root", str(self.target), "--pre-restore-output-dir", str(self.root / "cli-before"),
            ])
            self.assertEqual(result["status"], "restored_to_production")
            self.assert_groups({"pushed_plans/ok.json": b"{}\n"})
            invoke(backup_cli.main, ["create", "--project-root", str(self.target), "--output-dir",
                                     str(self.root / "cli-strict"), "--backup-status", proof])


class TestTrack4Guards(unittest.TestCase):
    def test_g07_untouched_protected_files_eof_sqlite_registry_and_prior_guards_hold(self):
        self.assertEqual(len(PROTECTED), 26)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name in ("runtime_restore.py", "runtime_backup.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(text)-len(text.rstrip("\n")), 1, name)
        for source in ("payloads/publish.tmp", "pushed_plans/item.lock"):
            with self.assertRaises(restore.ManifestVerificationError):
                restore._top_source_root(source)
            with self.assertRaises(restore.ManifestVerificationError):
                restore._candidate_path(ROOT, source)
        r73.TestTrack4Guards("test_g07_untouched_protected_files_l3_r72_migration_boundary_eof_and_prior_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        r73.TestTrack4Guards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
