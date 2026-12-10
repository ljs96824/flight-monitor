"""Production-restore path validation and failure cleanup in isolated fixtures."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import runtime_backup as backup
import runtime_restore as restore
from scripts import runtime_backup as cli
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture, _write_sqlite
from tests import test_r71_runtime_artifact_classification_and_restore_contracts as r71
from tests.test_r65_backup_sidecar_restore_forensic_contracts import read_database


ROOT = Path(__file__).resolve().parents[1]
LEDGER = "delivery_receipts.json"
CORRUPT = b"{corrupt-biz04"
SOURCE_SUBSCRIPTIONS = b'[{"id":"replacement"}]\n'
SOURCE_LEDGER = b"{}\n"
PROTECTED = {
    **r71.PROTECTED,
    "runtime_backup.py": (46028, "ec6041ee746c4694454e924a2f790410ed5341b92d05af2f82b5b9b5aa5f25be"),
    "tests/test_r71_runtime_artifact_classification_and_restore_contracts.py": (
        19134, "aebc0683f10a48923fced177f0d85dff86ba98330a03c2e660930ed854bee4a3",
    ),
}


def _tree(root):
    return {path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
            for path in root.rglob("*")}


def _make_dir_link(link_path: Path, target_dir: Path):
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
                       check=True, capture_output=True)


def _remove_dir_link(path):
    if path.is_junction():
        os.rmdir(path)
    else:
        path.unlink(missing_ok=True)


class RestoreOutputContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source, source_data = _runtime_fixture(self.root / "source")
        (source_data / "prices.db").unlink()
        _write_sqlite(source_data / "prices.db", "replacement")
        (source_data / "subscriptions.json").write_bytes(SOURCE_SUBSCRIPTIONS)
        (source_data / LEDGER).write_bytes(SOURCE_LEDGER)
        self.archive = self.must_succeed(
            backup.create_runtime_backup, output_dir=self.root / "source-bundles",
            project_root=source, data_root=source_data, lock_path=self.root / "source.lock",
            permission_metadata_builder=_empty_permission_metadata, strict=True,
        )
        self.project, self.data = _runtime_fixture(self.root / "production")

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
                self.fail(f"{fn.__name__} raised {type(exc).__name__}, expected {expected_exc.__name__}: {exc}")
            return exc
        self.fail(f"{fn.__name__} did not raise {expected_exc.__name__}")

    def restore_args(self, output, lock, forensic=False):
        return dict(
            archive_path=self.archive["archive_path"], checksum_path=self.archive["checksum_path"],
            force_production=True, confirmation="RESTORE", project_root=self.project,
            pre_restore_output_dir=output, lock_path=lock, forensic_pre_restore=forensic,
            permission_metadata_builder=_empty_permission_metadata,
        )

    def assert_rejected(self, output, lock, forensic=False, expected=backup.InvalidBackupOutput):
        before = _tree(self.project)
        with patch.object(restore, "acquire_collection_singleflight",
                          wraps=restore.acquire_collection_singleflight) as acquire, patch.object(
            restore, "restore_runtime_backup", wraps=restore.restore_runtime_backup,
        ) as unpack:
            exc = self.assert_raises_exact(expected, restore.restore_to_production,
                                           **self.restore_args(output, lock, forensic))
        acquire.assert_not_called()
        unpack.assert_not_called()
        self.assertFalse(lock.exists())
        self.assertEqual(_tree(self.project), before)
        return exc

    def strict_backup(self, name):
        result = self.must_succeed(
            backup.create_runtime_backup, output_dir=self.root / name,
            project_root=self.project, data_root=self.data, strict=True,
            lock_path=self.root / f"{name}.lock", permission_metadata_builder=_empty_permission_metadata,
        )
        self.assertEqual(result["status"], "created")

    def outside_cwd(self, name):
        cwd = self.root / name
        cwd.mkdir()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(cwd)
        return cwd

    def test_g01_normal_restore_rejects_pre_restore_output_inside_data_root_before_candidate_extraction_and_keeps_strict_backup_green(self):
        for index, output in enumerate((self.data, self.data / "pre-restore")):
            before = _tree(self.data)
            self.assert_rejected(output, self.root / "g01.lock")
            self.assertEqual(_tree(self.data), before)
            self.strict_backup(f"post-g01-{index}")

    def test_g02_normal_restore_rejects_pre_restore_output_inside_project_root_with_zero_filesystem_or_singleflight_side_effects(self):
        for forensic in (False, True):
            for output in (self.project, self.project / "pre-restore", self.project / "nested" / "pre"):
                exc = self.assert_rejected(output, self.root / "g02.lock", forensic)
                self.assertEqual(str(exc), "--output-dir不得位于project_root或data_root内")

    def test_g03_relative_pre_restore_output_dir_is_rejected_upfront_in_both_normal_and_forensic_modes(self):
        cwd = self.outside_cwd("outside_cwd")
        for forensic in (False, True):
            for relative in ("rel-pre", "./nested/rel-pre"):
                exc = self.assert_rejected(relative, self.root / "g03.lock", forensic)
                self.assertEqual(str(exc), "--output-dir必须是绝对路径")
                self.assertEqual(list(cwd.iterdir()), [])

    def test_g04_symlink_or_junction_resolving_into_project_or_data_is_rejected_before_candidate_extraction(self):
        links = self.root / "links"
        links.mkdir()
        to_data, to_project = links / "to-data", links / "to-project"
        for path, target in ((to_data, self.data), (to_project, self.project)):
            _make_dir_link(path, target)
            self.addCleanup(_remove_dir_link, path)
        for output in (to_data, to_data / "sub", to_project, to_project / "sub"):
            self.assert_rejected(output, self.root / "g04.lock")
        for output in (to_data, to_project):
            exc = self.assert_rejected(output, self.root / "g04.lock", True,
                                       backup.RuntimeStateValidationError)
            self.assertEqual(str(exc), "现场留存不允许符号链接或目录联接")
        self.strict_backup("post-g04")

    def test_g05_cli_production_restore_rejects_invalid_pre_restore_output_dir_with_zero_candidate_residue_and_redacted_forensic_stderr(self):
        cwd = self.outside_cwd("cli_cwd")
        before = _tree(self.project)
        lock = self.root / "cli.lock"
        with patch.dict(os.environ, {"COLLECTION_LOCK_PATH": str(lock)}):
            for forensic in (False, True):
                for output in (str(self.data / "cli-pre"), str(self.project / "cli-pre"), "relative-cli-pre"):
                    out, err = io.StringIO(), io.StringIO()
                    args = [
                        "restore", "--archive", str(self.archive["archive_path"]),
                        "--force-production", "--confirm-production-restore", "RESTORE",
                        "--project-root", str(self.project), "--pre-restore-output-dir", output,
                    ]
                    if forensic:
                        args.append("--forensic-pre-restore")
                    with redirect_stdout(out), redirect_stderr(err):
                        result = cli.main(args)
                    self.assertEqual(result, 1)
                    self.assertEqual(out.getvalue(), "")
                    self.assertIn("InvalidBackupOutput", err.getvalue())
                    self.assertNotIn("Traceback", err.getvalue())
                    if forensic:
                        self.assertNotIn(str(self.root), err.getvalue())
                    self.assertEqual(_tree(self.project), before)
                    self.assertEqual(list(cwd.iterdir()), [])
                    self.assertFalse(lock.exists())
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                result = cli.main(["create", "--project-root", str(self.project),
                                   "--output-dir", str(self.root / "cli-clean-backup")])
            self.assertEqual(result, 0, err.getvalue())

    def test_g06_biz04_corrupt_business_ledger_blocks_normal_restore_without_candidate_leak_while_forensic_pre_restore_recovers(self):
        (self.data / LEDGER).write_bytes(CORRUPT)
        before = {name: (self.data / name).read_bytes()
                  for name in (LEDGER, "prices.db", "subscriptions.json")}
        output, lock = self.root / "valid-pre", self.root / "g06.lock"
        self.assert_raises_exact(backup.RuntimeStateValidationError, restore.restore_to_production,
                                 **self.restore_args(output, lock))
        self.assertEqual({name: (self.data / name).read_bytes() for name in before}, before)
        self.assertEqual(list(output.glob("flight-monitor-*.tar.gz")), [])
        self.assertEqual(list(output.glob("candidate-*")), [])

        result = self.must_succeed(restore.restore_to_production, **self.restore_args(output, lock, True))
        self.assertEqual(result["status"], "restored_to_production")
        bundles = list(output.glob("flight-monitor-forensic-*.tar.gz"))
        self.assertEqual(len(bundles), 1)
        with tarfile.open(bundles[0], "r:gz", encoding="utf-8") as bundle:
            self.assertEqual(bundle.extractfile(f"raw_data/{LEDGER}").read(), CORRUPT)
            manifest = json.load(bundle.extractfile("manifest.json"))
            self.assertIn((LEDGER, "validation"), {(i["path"], i["type"]) for i in manifest["forensic_issues"]})
        self.assertEqual((self.data / LEDGER).read_bytes(), SOURCE_LEDGER)
        self.assertEqual((self.data / "subscriptions.json").read_bytes(), SOURCE_SUBSCRIPTIONS)
        self.assertEqual(read_database(self.data / "prices.db"), ("ok", [("replacement",)]))


class TestTrack4Guards(unittest.TestCase):
    def test_g07_protected_files_eof_sqlite_registry_and_r71_guards_hold(self):
        self.assertEqual(len(PROTECTED), 24)
        for name, expected in PROTECTED.items():
            blob = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(blob), hashlib.sha256(blob).hexdigest()), expected, name)
        for name, count in {
            "notifier.py": 18, "analyzer.py": 7, "main.py": 1, "email_notifier.py": 1,
            "delivery_receipts.py": 1, "subscription_preflight.py": 1, "runtime_backup.py": 1, "runtime_restore.py": 1,
        }.items():
            source = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(source) - len(source.rstrip("\n")), count, name)
        r71.TestTrack4Guards("test_g07_protected_files_eof_sqlite_registry_and_prior_backup_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        r71.TestTrack4Guards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
