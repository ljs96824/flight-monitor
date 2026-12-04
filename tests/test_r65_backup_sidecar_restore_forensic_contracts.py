"""R65 healthy backup, grouped restore, and forensic capture contracts."""
from contextlib import closing, redirect_stderr, redirect_stdout
import inspect
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from collection_singleflight import acquire_collection_singleflight
import runtime_backup as backup
import runtime_restore as restore
from scripts import runtime_backup as cli
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture
from tests import test_r64_internal_source_cache_ledger_migration_contracts as r64


DB = "observations.sqlite3"
SQLITE = ("prices.db", DB)
SUFFIXES = ("-journal", "-wal", "-shm")
HEALTHY_KEYS = {
    "status", "backup_id", "archive_sha256", "file_count", "total_bytes",
    "sqlite_integrity", "json_valid", "replay_sha256", "production_state_changed", "real_api_calls",
}


def read_database(path: Path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
        return conn.execute("pragma integrity_check").fetchone()[0], conn.execute(
            "select marker from sample order by id"
        ).fetchall()


def live_wal(path: Path, marker: str):
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("pragma journal_mode=wal").fetchone()[0] == "wal"
        conn.execute("pragma wal_autocheckpoint=0")
        conn.execute("insert into sample(marker) values (?)", (marker,))
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise


def cold_journal(path: Path, marker: str):
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("pragma journal_mode=persist").fetchone()[0] == "persist"
        conn.execute("insert into sample(marker) values (?)", (marker,))
        conn.commit()
    journal = path.with_name(path.name + "-journal").read_bytes()
    assert len(journal) > 28 and journal[:28] == bytes(28)
    return journal


def healthy_backup_locks(data: Path):
    for name in ("api_usage.json", "subscriptions.json", "feedback.json", "runtime_config.yaml"):
        (data / (name + ".lock")).write_bytes(b"\0")


def raw_tree(root: Path):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Fixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project, self.data = _runtime_fixture(self.root / "production")

    def backup(self, project=None, output="out", **kwargs):
        project = project or self.project
        return backup.create_runtime_backup(
            project_root=project, output_dir=self.root / output,
            lock_path=project.parent / "capture.lock", permission_metadata_builder=_empty_permission_metadata,
            **kwargs,
        )

    def replacement(self):
        candidate, data = _runtime_fixture(self.root / "candidate")
        with closing(sqlite3.connect(data / DB)) as conn:
            conn.execute("update sample set marker = 'replacement'")
            conn.commit()
        return Path(self.backup(candidate, output="candidate-backup")["archive_path"])

    def replace(self, archive, output="pre", **kwargs):
        return restore.restore_to_production(
            archive, force_production=True, confirmation="RESTORE", project_root=self.project,
            pre_restore_output_dir=self.root / output, lock_path=self.root / "restore.lock",
            permission_metadata_builder=_empty_permission_metadata, **kwargs,
        )

    def broken(self):
        for name, content in {
            DB: b"not a database", DB+"-wal": b"old WAL bytes", DB+"-journal": b"old journal bytes",
            "subscriptions.json": b'{"incomplete":', "bad.jsonl": b"\xff",
            "bad.yaml": b"broken: [", "crash_dump.bin": b"\0dump\xff",
            "backup_status.json": b'{"verified_restore_at":"previous"}\n',
            "job.tmp": b"skip", ".item.partial-123": b"skip", "ignored.lock": b"skip",
        }.items():
            (self.data / name).write_bytes(content)
        (self.data / "prices.db").unlink()
        return raw_tree(self.data)

    def forensic_supported(self):
        self.assertIn("forensic", inspect.signature(backup.create_runtime_backup).parameters)

    def capture_forensic(self, output="forensic"):
        self.forensic_supported()
        result = self.backup(output=output, forensic=True, status_path=self.data / "backup_status.json")
        self.assertEqual(result["status"], "forensic_preserved")
        return Path(result["archive_path"])

    def install_quiet_wal(self):
        db = self.data / DB
        with closing(live_wal(db, "previous-wal-only")):
            members = {name: (self.data / name).read_bytes() for name in (DB, DB+"-wal", DB+"-shm")}
        # Reconstitute a quiescent group: a live SQLite handle can prevent rename on Windows.
        for name, content in members.items():
            (self.data / name).write_bytes(content)
        self.assertGreater(len(members[DB+"-wal"]), 32)
        return members

    def invoke(self, args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(args)
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn("Traceback", err.getvalue())
        return code, out.getvalue(), err.getvalue()


class TestTrack1SQLite(Fixture, unittest.TestCase):
    def test_g01_strict_backup_reads_committed_wal_but_rejects_unmanaged_files(self):
        healthy_backup_locks(self.data)
        with closing(live_wal(self.data / SQLITE[0], "wal-prices")), closing(live_wal(self.data / DB, "wal-observations")):
            for name in SQLITE:
                self.assertGreater((self.data / (name+"-wal")).stat().st_size, 32)
                self.assertTrue((self.data / (name+"-shm")).is_file())
                self.assertFalse((self.data / (name+"-journal")).exists())
            before = raw_tree(self.data)
            try:
                result = self.backup()
            except backup.UnknownRuntimePathsError as exc:
                self.fail(f"managed sidecars blocked strict backup: {exc}")
            after = raw_tree(self.data)
            self.assertEqual(before.keys(), after.keys())
            allowed = {name+"-shm" for name in SQLITE}
            self.assertTrue({name for name in before if before[name] != after[name]} <= allowed)
            with tarfile.open(result["archive_path"], "r:gz", encoding="utf-8") as tf:
                self.assertFalse(any(n.endswith(SUFFIXES) for n in tf.getnames()))
            restored = restore.restore_runtime_backup(result["archive_path"], destination=self.root / "isolated")
            self.assertTrue(restored["sqlite_integrity"])
            for name, marks in (("prices.db", ["prices", "wal-prices"]), (DB, ["observations", "wal-observations"])):
                self.assertEqual(read_database(Path(restored["path"]) / "core_snapshot" / name),
                                 ("ok", [(m,) for m in marks]))

        project, data = _runtime_fixture(self.root / "cold")
        healthy_backup_locks(data)
        for name in SQLITE:
            cold_journal(data / name, "persisted")
        before = raw_tree(data)
        result = self.backup(project, output="cold-backup")
        self.assertEqual(raw_tree(data), before)
        with tarfile.open(result["archive_path"], "r:gz", encoding="utf-8") as tf:
            self.assertFalse(any(n.endswith(SUFFIXES) for n in tf.getnames()))
        restored = restore.restore_runtime_backup(result["archive_path"], destination=self.root / "cold-isolated")
        self.assertTrue(restored["sqlite_integrity"])
        for name, initial in (("prices.db", "prices"), (DB, "observations")):
            self.assertEqual(read_database(Path(restored["path"]) / "core_snapshot" / name),
                             ("ok", [(initial,), ("persisted",)]))

        project, data = _runtime_fixture(self.root / "hot")
        healthy_backup_locks(data)
        (data / "prices.db-journal").write_bytes(bytes.fromhex("d9d505f920a163d7")+bytes(4088))
        before = raw_tree(data)
        with self.assertRaisesRegex(backup.RuntimeStateValidationError, "^核心快照创建失败: OperationalError$") as error:
            self.backup(project, output="hot-backup")
        self.assertIsInstance(error.exception.__cause__, sqlite3.OperationalError)
        with patch.object(backup, "resolve_collection_lock_path", return_value=self.root / "hot-cli.lock"):
            code, stdout, stderr = self.invoke(["create", "--project-root", str(project), "--output-dir", str(self.root / "hot-cli")])
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("RuntimeStateValidationError", stderr)
        self.assertNotIn(str(self.root), stderr)
        self.assertEqual(raw_tree(data), before)

        for unknown in ("rogue.db-wal", "future_state.bin"):
            p = self.data / unknown
            p.write_bytes(b"unknown")
            try:
                with self.assertRaisesRegex(backup.UnknownRuntimePathsError, unknown):
                    self.backup()
            finally:
                p.unlink()

    def test_g02_group_switch_success_and_injected_rollback(self):
        archive = self.replacement()
        cold = cold_journal(self.data / DB, "previous-persist")
        before = {DB: (self.data / DB).read_bytes(), DB+"-journal": cold}

        def fail_after_install(_, destination, __):
            if destination.name == DB:
                self.assertTrue(all(not (self.data / (DB+s)).exists() for s in SUFFIXES))
                destination.with_name(DB+"-shm").write_bytes(b"candidate sidecar")
                raise RuntimeError("switch injected")

        try:
            with self.assertRaisesRegex(RuntimeError, "^switch injected$"):
                self.replace(archive, output="failed", switch_hook=fail_after_install)
        except backup.UnknownRuntimePathsError as exc:
            self.fail(f"old group prevented restore: {exc}")
        self.assertEqual({n: (self.data / n).read_bytes() for n in before}, before)
        self.assertFalse(any((self.data / (DB+s)).exists() for s in ("-shm", "-wal")))

        result = self.replace(archive, output="successful")
        hold = Path(result["rollback_path"])
        self.assertEqual({n: (hold / n).read_bytes() for n in before}, before)
        self.assertTrue(all(not (self.data / (DB+s)).exists() for s in SUFFIXES))
        self.assertEqual(read_database(self.data / DB), ("ok", [("replacement",)]))

        self.project, self.data = _runtime_fixture(self.root / "wal-rollback")
        before = self.install_quiet_wal()
        with self.assertRaisesRegex(RuntimeError, "^switch injected$"):
            self.replace(archive, output="wal-failed", switch_hook=fail_after_install, forensic_pre_restore=True)
        self.assertEqual({n: (self.data / n).read_bytes() for n in before}, before)
        self.assertFalse((self.data / (DB+"-journal")).exists())
        with closing(sqlite3.connect(self.data / DB)) as c:
            self.assertEqual(c.execute("pragma integrity_check").fetchone(), ("ok",))
            self.assertEqual(c.execute("select marker from sample order by id").fetchall(),
                             [("observations",), ("previous-wal-only",)])

        self.project, self.data = _runtime_fixture(self.root / "wal-success")
        before = self.install_quiet_wal()
        result = self.replace(archive, output="wal-switched", forensic_pre_restore=True)
        hold = Path(result["rollback_path"])
        self.assertEqual({n: (hold / n).read_bytes() for n in before}, before)
        archives = list((self.root / "wal-switched").glob("flight-monitor-forensic-*.tar.gz"))
        self.assertEqual(len(archives), 1)
        with tarfile.open(archives[0], "r:gz", encoding="utf-8") as tf:
            self.assertEqual({n: tf.extractfile("raw_data/"+n).read() for n in before}, before)
        self.assertTrue(all(not (self.data / (DB+s)).exists() for s in SUFFIXES))
        self.assertEqual(read_database(self.data / DB), ("ok", [("replacement",)]))


class TestTrack2Forensic(Fixture, unittest.TestCase):
    def test_g03_preserve_raw_bytes_and_never_refresh_status(self):
        before = self.broken()
        with self.assertRaises(backup.RuntimeBackupError):
            self.backup()
        self.forensic_supported()
        with patch.object(backup, "record_backup_created") as record, patch.object(backup, "create_readonly_snapshot") as snapshot:
            archive = self.capture_forensic()
        record.assert_not_called()
        snapshot.assert_not_called()
        self.assertTrue(archive.name.startswith("flight-monitor-forensic-"))
        self.assertEqual(restore.verify_archive_checksum(archive), backup.sha256_file(archive))
        with tarfile.open(archive, "r:gz", encoding="utf-8") as tf:
            m = json.load(tf.extractfile("manifest.json"))
            self.assertEqual(m["manifest_version"], "runtime_forensic_manifest_v1")
            self.assertEqual(m["backup_mode"], "forensic")
            self.assertIs(m["healthy_backup"], False)
            self.assertEqual(m["missing_required"], ["prices.db"])
            actual = {n.removeprefix("raw_data/"): tf.extractfile(n).read()
                      for n in tf.getnames() if n.startswith("raw_data/") and tf.getmember(n).isfile()}
            self.assertEqual(actual, {n: b for n,b in before.items() if n not in ("job.tmp", ".item.partial-123", "ignored.lock")})
            issues = {(i["path"], i["type"]) for i in m["forensic_issues"]}
            self.assertTrue({(DB, "validation"), ("subscriptions.json", "validation"), ("bad.jsonl", "validation"),
                             ("bad.yaml", "validation"), ("prices.db", "missing_required"), ("crash_dump.bin", "unclassified")} <= issues)
            self.assertNotIn(str(self.root), json.dumps(m))
        self.assertEqual((self.data / "backup_status.json").read_bytes(), before["backup_status.json"])
        gate = acquire_collection_singleflight("busy", lock_path=self.project.parent / "capture.lock", heartbeat_interval_seconds=0)
        try:
            blocked = self.backup(forensic=True, output="busy")
            self.assertEqual((blocked["status"], blocked["exit_code"]), ("busy", 2))
            self.assertFalse((self.root / "busy").exists())
            self.assertNotIn("holder", blocked)
        finally:
            gate.release()

    def test_g04_all_restore_paths_reject_forensic_archives(self):
        self.broken()
        archive = self.capture_forensic()
        before = raw_tree(self.data)
        dest = self.root / "rejected"
        with self.assertRaises(restore.ManifestVerificationError):
            restore.restore_runtime_backup(archive, destination=dest)
        self.assertFalse(dest.exists())
        with self.assertRaises(restore.ManifestVerificationError):
            restore.rehearse_runtime_backup(archive, route="SHA-OSA", restore_destination=dest)
        self.assertFalse(dest.exists())
        self.assertIn("forensic_pre_restore", inspect.signature(restore.restore_to_production).parameters)
        with self.assertRaises(restore.ManifestVerificationError):
            self.replace(archive, forensic_pre_restore=True)
        with self.assertRaises(restore.ManifestVerificationError):
            self.replace(archive, output="rejected-normal")
        self.assertEqual(raw_tree(self.data), before)
        root = self.root / "manifest-only"
        root.mkdir()
        (root / "manifest.json").write_text(json.dumps({
            "manifest_version": backup.MANIFEST_VERSION, "healthy_backup": False, "files": [],
        }), encoding="utf-8")
        with self.assertRaises(restore.ManifestVerificationError):
            restore.verify_restored_runtime(root)


class TestTrack3EmergencyAndCli(Fixture, unittest.TestCase):
    def test_g05_candidate_must_verify_before_emergency_preservation_and_switch(self):
        self.assertIn("forensic_pre_restore", inspect.signature(restore.restore_to_production).parameters)
        healthy = self.replacement()
        self.broken()
        forensic = self.capture_forensic()
        before = raw_tree(self.data)
        invalid = self.root / "tampered.tar.gz"
        invalid.write_bytes(healthy.read_bytes()+b"tampered")
        checksum = Path(str(healthy)+".sha256")
        with self.assertRaises(restore.ArchiveChecksumMismatch):
            self.replace(invalid, checksum_path=checksum, output="invalid", forensic_pre_restore=True)
        with self.assertRaises(restore.ManifestVerificationError):
            self.replace(forensic, output="invalid-forensic", forensic_pre_restore=True)
        self.assertEqual(raw_tree(self.data), before)
        self.assertFalse(list(self.root.glob("invalid*/flight-monitor-*.tar.gz")))
        result = self.replace(healthy, output="emergency", forensic_pre_restore=True)
        self.assertEqual(result["status"], "restored_to_production")
        captured = list((self.root / "emergency").glob("flight-monitor-forensic-*.tar.gz"))
        self.assertEqual(len(captured), 1)
        with tarfile.open(captured[0], "r:gz", encoding="utf-8") as tf:
            for n in (DB, DB+"-wal", DB+"-journal", "subscriptions.json", "backup_status.json", "crash_dump.bin"):
                self.assertEqual(tf.extractfile("raw_data/"+n).read(), before[n])
        self.assertEqual((self.data / "backup_status.json").read_bytes(), before["backup_status.json"])
        self.assertEqual(read_database(self.data / DB), ("ok", [("replacement",)]))
        self.assertTrue(all(not (self.data / (DB+s)).exists() for s in SUFFIXES))
        self.assertTrue((self.data / "prices.db").is_file())

    def test_g06_cli_redaction_option_gates_and_default_keys(self):
        args = ["--output-dir", str(self.root / "cli-backup"), "--project-root", str(self.project)]
        code, stdout, _ = self.invoke(["create", *args])
        self.assertEqual(code, 0)
        self.assertEqual(set(json.loads(stdout)), HEALTHY_KEYS)
        before = self.broken()
        code, stdout, stderr = self.invoke(["create", *args, "--forensic", "--backup-status", str(self.data / "backup_status.json")])
        self.assertEqual(code, 0)
        result = json.loads(stdout)
        self.assertEqual((result["status"], result["healthy_backup"], result["production_state_changed"], result["real_api_calls"]),
                         ("forensic_preserved", False, False, 0))
        self.assertNotIn(str(self.root), stdout+stderr)
        self.assertTrue({"pid", "hostname", "route", "archive_path", "holder"}.isdisjoint(result))
        self.assertEqual((self.data / "backup_status.json").read_bytes(), before["backup_status.json"])
        for bad in (["create", *args, "--forensic", "--route", "SHA-OSA"],
                    ["create", *args, "--forensic", "--pair", "PVG-KIX"],
                    ["rehearse", *args, "--forensic", "--route", "SHA-OSA"],
                    ["restore", "--archive", str(self.root/"unused"), "--forensic-pre-restore"]):
            code, _, stderr = self.invoke(bad)
            self.assertNotEqual(code, 0)
            self.assertNotIn(str(self.root), stderr)


class TestTrack4Guards(unittest.TestCase):
    def test_g07_guard_suites_and_schema_version_remain_intact(self):
        self.assertEqual(backup.RUNTIME_BACKUP_SPEC["version"], "runtime_backup_v2")
        names = [
            "test_sqlite_connection_lifecycle", "test_runtime_backup", "test_runtime_restore", "test_runtime_backup_cli",
            "tests.test_r46_runtime_backup_stdout_log_contracts",
            "tests.test_r64_internal_source_cache_ledger_migration_contracts",
        ]
        suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        report = io.StringIO()
        result = unittest.TextTestRunner(stream=report).run(suite)
        self.assertTrue(result.wasSuccessful(), report.getvalue())

    def test_g08_notification_baselines_are_exact(self):
        r64.TestTrack4Guards("test_g08_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()
