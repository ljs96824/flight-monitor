"""R76: validate quota settings without blocking emergency evidence preservation."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

from config_loader import RuntimeConfigError, load_merged_config, load_standalone_config, validate_runtime_config
from runtime_backup import RuntimeStateValidationError, create_runtime_backup
from runtime_restore import ManifestVerificationError, restore_to_production, verify_restored_runtime
from scripts import runtime_backup as backup_cli
from test_runtime_backup import _empty_permission_metadata, _runtime_fixture


ROOT = Path(__file__).resolve().parents[1]
PROTECTED = {
    "main.py": (196217, "341389ebe037cc5e6fb431e00068412dc530722989419d0c6c94fa22174f069c"),
    "analyzer.py": (582281, "b3c920c3115ff5c347d511cffff9f225fc2bcaec3c4d0d5d0a5a7964e6957213"),
    "notifier.py": (674919, "58a51f785ac5b25af87e3fe75ce087a82484d1bc6584293072b6db7c31d05149"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (27157, "aeb80b0ed6de7f4d998e1989ea92e1ad41971178ee483f638730617d634f719e"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
    "readonly_snapshot.py": (8707, "58b95b03e959352b0678383953848e78b4024e562e8b0828e36fcf6b73b49b94"),
    "backup_status.py": (16559, "87fb848baf81742b354576938207f40610462d90418f83a43581afa036c3921f"),
    "collection_singleflight.py": (12419, "58522eb952d72bddf858a51144544b74a9e177c4eb347884194417a8515100e9"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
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
CONFIG = "runtime_config.yaml"
QUOTA = "runtime.source_quota_budget.juhe"
BAD_DATE = "added_at: 2026-02-31"
CORRUPT = (
    'added: "bad"', "added: [100]", "added: .inf", "added: .nan", "added: true",
    "added: 1.5", "added: 0", BAD_DATE, "console_remaining: .inf",
)


def _lf_meta(path):
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return len(raw), hashlib.sha256(raw).hexdigest()


def _files(data):
    return {p.relative_to(data): p.read_bytes() for p in data.rglob("*") if p.is_file()}


class QuotaContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project, self.data = _runtime_fixture(self.root / "live")
        self.path = self.data / CONFIG
        self.healthy = self.path.read_bytes()
        self.lock = self.root / "sandbox.lock"
        self.status = self.root / "proof.json"
        self.enterContext(patch.dict(os.environ, {"COLLECTION_LOCK_PATH": str(self.lock)}))
        for name in ("api_usage.json", "subscriptions.json", "feedback.json", CONFIG,
                     "delivery_receipts.json", "low_price_notice_state.json"):
            (self.data / (name + ".lock")).write_bytes(b"\0")

    def must_succeed(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            self.fail(f"{fn.__name__}: {type(exc).__name__}: {exc}")

    def assert_raises_exact(self, expected_cls, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            self.assertIs(type(exc), expected_cls, f"{fn.__name__}: {exc!r}")
            return exc
        self.fail(f"{fn.__name__} did not raise {expected_cls.__name__}")

    def check_config(self, payload, field=None):
        self.path.write_text(yaml.safe_dump(payload), encoding="utf-8")
        for fn, args, kwargs in (
            (validate_runtime_config, (payload,), {}),
            (load_merged_config, (), {"runtime_path": self.path}),
        ):
            if field is None:
                self.must_succeed(fn, *args, **kwargs)
            else:
                error = self.assert_raises_exact(RuntimeConfigError, fn, *args, **kwargs)
                self.assertIn(field, str(error))

    def test_g01_packs_added_enforces_strict_positive_int_and_wraps_all_invalid_types_into_path_specific_runtime_config_error(self):
        payload = yaml.safe_load(self.healthy)
        packs = payload["source_quota_budget"]["juhe"]["packs"]
        for value in (True, False, 0, -1, -550, 1.5, 100.0, float("inf"), float("-inf"), float("nan"),
                      "100", "bad", None, [100], {"added": 100}, date(2026, 8, 1), b"100", {100}):
            packs[0]["added"] = value
            self.check_config(payload, QUOTA + ".packs[0].added")
        for value in (1, 550):
            for added_at in (date(2026, 8, 1), "2026-08-01"):
                packs[0].update(added=value, added_at=added_at)
                self.check_config(payload)
        packs.append(dict(packs[0], id="second-pack"))
        for value in (True, "bad", float("inf")):
            packs[1]["added"] = value
            self.check_config(payload, QUOTA + ".packs[1].added")

    def test_g02_adjacent_quota_fields_and_unquoted_invalid_yaml_dates_isolate_all_exceptions_into_runtime_config_error(self):
        for value in (None, [], "text", 123):
            error = self.assert_raises_exact(RuntimeConfigError, validate_runtime_config, value)
            self.assertEqual(str(error), "runtime根节点必须是对象")

        payload = yaml.safe_load(self.healthy)
        q = payload["source_quota_budget"]["juhe"]
        r, reserve = q["reconciliation"], q["reserve"]
        packs, pack = q["packs"], q["packs"][0]
        rec = QUOTA + ".reconciliation"
        for obj, key, field, values in (
            (payload, "source_quota_budget", "runtime.source_quota_budget", [None, []]),
            (payload["source_quota_budget"], "juhe", QUOTA, [None, "bad"]),
            (q, "packs", QUOTA + ".packs", [[], None, {}]),
            (packs, 0, QUOTA + ".packs[0]", ["bad", []]),
            (pack, "id", QUOTA + ".packs[0].id", ["", "   ", True, 123, ["p"], None]),
            (pack, "added_at", QUOTA + ".packs[0].added_at",
             [datetime(2026, 8, 1, 12), True, 20260801, "", "2026-08-01 ", "not-a-date"]),
            (q, "reconciliation", rec, [None, []]),
            (r, "checked_at", rec + ".checked_at", [None, "", True, 123, "bad", " 2026-08-01"]),
            (r, "console_remaining", rec + ".console_remaining",
             [-1, True, False, 90.0, 1.5, float("inf"), float("nan"), "90", [90], None]),
            (q, "reserve", QUOTA + ".reserve", [None, []]),
            (reserve, "epoch_started_at", QUOTA + ".reserve.epoch_started_at", [None, True, 123, "bad"]),
            (reserve, "target_date", QUOTA + ".reserve.target_date",
             [datetime(2026, 10, 1), True, 123, "2026-10-01T00:00:00+08:00", "bad"]),
            (payload, "RESEARCH_BASKET_ENABLED", "runtime.RESEARCH_BASKET_ENABLED", [1, "true"]),
            (payload, "RESEARCH_BASKET_STRATEGY", "runtime.RESEARCH_BASKET_STRATEGY",
             [True, 123, ["cohort_v2"], "unknown"]),
            (payload, "paused_research_routes", "runtime.paused_research_routes", [None, {}]),
            (payload, "subscriptions", "runtime.subscriptions", [None, {}]),
        ):
            original = obj[key]
            for bad in values:
                obj[key] = bad
                self.check_config(payload, field)
            obj[key] = original
        for obj, key, field in ((q, "reconciliation", rec), (r, "checked_at", rec + ".checked_at"),
                                (r, "console_remaining", rec + ".console_remaining")):
            original = obj.pop(key)
            self.check_config(payload, field)
            obj[key] = original
        for key in ("console_used", "local_ledger_used", "unrecorded_usage_adjustment"):
            signed = key == "unrecorded_usage_adjustment"
            invalid = (True, 1.5, float("inf"), "-1") if signed else (-1, True, 1.5, float("inf"), "10")
            for bad in invalid:
                r[key] = bad
                self.check_config(payload, rec + "." + key)
            valid = (-3, 0, 19, None) if signed else (0, 19, None)
            for good in valid:
                r[key] = good
                self.check_config(payload)
            del r[key]
        r["console_remaining"] = 0
        payload["RESEARCH_BASKET_STRATEGY"] = " Legacy "
        for good in (date(2026, 8, 2), datetime(2026, 8, 1), "2026-08-02",
                     "2026-08-01T00:00:00+08:00", "2026-08-01T00:00:00Z"):
            r["checked_at"] = reserve["epoch_started_at"] = good
            self.check_config(payload)
        with patch.object(yaml, "safe_load", side_effect=RecursionError):
            error = self.assert_raises_exact(RuntimeConfigError, load_standalone_config, self.path)
            self.assertIsInstance(error.__cause__, RecursionError)
        for field in (BAD_DATE, "epoch_started_at: 2026-02-31T25:99:99+08:00"):
            self.damage(field)
            for fn, kwargs in ((load_merged_config, {"runtime_path": self.path}),
                               (load_standalone_config, {"path": self.path})):
                error = self.assert_raises_exact(RuntimeConfigError, fn, **kwargs)
                self.assertIsInstance(error.__cause__, ValueError)
                self.assertIn("读取失败", str(error))

    def damage(self, line):
        key = line.split(":", 1)[0].encode("ascii") + b":"
        original, = (s.strip() for s in self.healthy.splitlines() if s.strip().startswith(key))
        raw = self.healthy.replace(original, line.encode("ascii"), 1)
        self.assertNotEqual(raw, self.healthy)
        self.path.write_bytes(raw)
        return raw

    def backup(self, output, **options):
        return create_runtime_backup(project_root=self.project, output_dir=output,
                                     lock_path=self.lock, status_path=self.status,
                                     permission_metadata_builder=_empty_permission_metadata, **options)

    def healthy_archive(self):
        source, source_data = _runtime_fixture(self.root / "source")
        result = self.must_succeed(create_runtime_backup, project_root=source, output_dir=self.root / "source-out",
                                   lock_path=self.lock, permission_metadata_builder=_empty_permission_metadata)
        return result["archive_path"], (source_data / CONFIG).read_bytes()

    def restore(self, archive, output, forensic):
        return restore_to_production(archive, project_root=self.project, pre_restore_output_dir=output,
                                     force_production=True, confirmation="RESTORE", lock_path=self.lock,
                                     permission_metadata_builder=_empty_permission_metadata,
                                     forensic_pre_restore=forensic)

    def forensic_contents(self, output, raw):
        archives = list(output.glob("flight-monitor-forensic-*.tar.gz"))
        self.assertEqual(len(archives), 1)
        archive = archives[0]
        unpacked = output / "inspection"
        with tarfile.open(archive, "r:gz", encoding="utf-8") as bundle:
            bundle.extractall(unpacked, filter="data")
        self.assertEqual((unpacked / "raw_data" / CONFIG).read_bytes(), raw)
        manifest = json.loads((unpacked / "manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(any(row["path"] == CONFIG and row["type"] == "validation" and row.get("error")
                            for row in manifest["forensic_issues"]))
        return archive, unpacked

    def test_g03_healthy_runtime_backup_fails_closed_with_validation_error_across_corrupt_quota_configs_without_side_effects(self):
        for i, line in enumerate(CORRUPT):
            self.damage(line)
            output = self.root / f"blocked-{i}"
            before = _files(self.data)
            self.assert_raises_exact(RuntimeStateValidationError, self.backup, output, forensic=False)
            self.assertEqual(_files(self.data), before)
            self.assertFalse(any(output.glob("*")))
            self.assertFalse(self.status.exists())
            self.assertEqual(json.loads(self.lock.read_bytes()[1:].decode("utf-8"))["state"], "released")

    def test_g04_forensic_backup_isolates_all_quota_config_errors_and_preserves_exact_damaged_yaml_bytes(self):
        for i, line in enumerate(CORRUPT):
            raw = self.damage(line)
            output = self.root / f"forensic-{i}"
            result = self.must_succeed(self.backup, output, forensic=True)
            self.assertEqual(result["status"], "forensic_preserved")
            self.assertIs(result["healthy_backup"], False)
            self.assertEqual(result["exit_code"], 0)
            archive, unpacked = self.forensic_contents(output, raw)
            self.assertEqual(archive, Path(result["archive_path"]))
            self.assertEqual(self.path.read_bytes(), raw)
            self.assert_raises_exact(ManifestVerificationError, verify_restored_runtime, unpacked)
            self.assert_raises_exact(ManifestVerificationError, self.restore, archive, self.root / "refuse", False)

    def test_g05_production_restore_blocks_on_damaged_live_quota_config_normally_while_forensic_pre_restore_archives_and_recovers(self):
        archive, source = self.healthy_archive()
        for i, line in enumerate(('added: "bad"', "added: [100]", "added: .inf", "added: true", BAD_DATE)):
            raw = self.damage(line)
            output = self.root / f"pre-restore-{i}"
            before = _files(self.data)
            self.assert_raises_exact(RuntimeStateValidationError, self.restore, archive, output, False)
            self.assertEqual(_files(self.data), before)
            self.assertFalse(any(output.glob("flight-monitor-*.tar.gz")))
            self.assertFalse(any(output.glob("candidate-*")))
            result = self.must_succeed(self.restore, archive, output, True)
            self.assertEqual(result["status"], "restored_to_production")
            self.forensic_contents(output, raw)
            self.assertEqual(self.path.read_bytes(), source)
            healthy = self.must_succeed(self.backup, self.root / f"healthy-{i}", strict=True)
            self.assertEqual(healthy["status"], "created")

    def invoke(self, argv, expected):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = self.must_succeed(backup_cli.main, argv)
        self.assertEqual(status, expected, err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("pack-fixture", err.getvalue())
        self.assertNotIn(str(self.root), err.getvalue())
        self.assertNotIn("added:", err.getvalue())
        if not expected:
            result = json.loads(out.getvalue())
            self.assertNotIn(str(self.root), str(result))
            self.assertNotIn(self.root.as_posix(), str(result))
            return result

    def test_g06_backup_cli_and_readonly_quota_display_boundaries_stay_isolated_without_raw_tracebacks(self):
        import api_usage
        import config_loader

        # Importing main normally creates data/ and configures a file logger.
        mkdir = Path.mkdir

        def sandbox_mkdir(path, *args, **kwargs):
            if path != ROOT / "data":
                return mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", sandbox_mkdir), patch("logging.basicConfig"):
            import main
            import notifier

        archive, source = self.healthy_archive()
        common = ["--project-root", str(self.project), "--backup-status", str(self.status)]
        for i, line in enumerate(('added: "bad"', "added: true")):
            self.damage(line)
            output = self.root / f"cli-{i}"
            create = ["create", *common, "--output-dir", str(output)]
            self.invoke(create, 1)
            self.assertFalse(any(output.glob("*.tar.gz")))
            result = self.invoke([*create, "--forensic"], 0)
            self.assertEqual(result["status"], "forensic_preserved")
            self.assertIs(result["healthy_backup"], False)
            restored = self.invoke([
                "restore", "--archive", archive, *common, "--force-production",
                "--confirm-production-restore", "RESTORE", "--forensic-pre-restore",
                "--pre-restore-output-dir", str(self.root / f"before-{i}"),
            ], 0)
            self.assertEqual(restored["status"], "restored_to_production")
            self.assertEqual(self.path.read_bytes(), source)
            self.assertEqual(self.invoke(create, 0)["status"], "created")

        usage = self.data / "api_usage.json"
        with (patch.object(config_loader, "RUNTIME_CONFIG_PATH", self.path),
              patch.object(api_usage, "DEFAULT_USAGE_PATH", usage),
              patch.object(main, "API_USAGE_PATH", usage),
              patch.object(main, "RUNTIME_SETTINGS_PATH", self.path),
              patch.object(main, "CONFIG_PATH", config_loader.DEFAULT_CONFIG_PATH)):
            for line in ('added: "bad"', "added: true", BAD_DATE):
                self.damage(line)
                before = _files(self.data)
                self.assert_raises_exact(config_loader.RuntimeConfigError, config_loader.load_merged_config,
                                         config_loader.DEFAULT_CONFIG_PATH, self.path)
                self.assert_raises_exact(config_loader.RuntimeConfigError, main._collection_plan_log_options)
                with patch.object(notifier, "safe_log") as log:
                    self.assertEqual(self.must_succeed(notifier._quota_overview_text),
                                     "配额总览:运行配置不可用(禁止真实API)")
                    self.assertTrue(any("[配额总览] 运行配置不可用,禁止真实API" in call.args[0]
                                        for call in log.call_args_list))
                self.assertEqual(_files(self.data), before)


class QuotaGuards(unittest.TestCase):
    def test_g07_untouched_25_protected_files_l3_migration_invariants_eof_and_prior_guards_hold(self):
        from tests import test_r69_budget_and_quota_display_exception_isolation_contracts as r69
        from tests import test_r70_flexible_return_preflight_and_channel_compensation_contracts as r70
        from tests import test_r71_runtime_artifact_classification_and_restore_contracts as r71
        from tests import test_r72_pre_restore_output_dir_prevalidation_contracts as r72
        from tests import test_r73_runtime_business_file_classification_contracts as r73
        from tests import test_r74_legacy_archive_production_restore_contracts as r74
        from tests import test_r75_restore_absent_and_omitted_semantics_contracts as r75

        self.assertEqual(len(PROTECTED), 25)
        for name, expected in PROTECTED.items():
            self.assertEqual(_lf_meta(ROOT / name), expected, name)
        for name in ("config_loader.py", "runtime_backup.py", "runtime_restore.py"):
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), 1, name)
        for module in (r69, r70, r71):
            self.assertEqual(module.PROTECTED["config_loader.py"], _lf_meta(ROOT / "config_loader.py"))
        for module in (r72, r74):
            self.assertEqual(module.PROTECTED["runtime_backup.py"], _lf_meta(ROOT / "runtime_backup.py"))
        for module in (r69, r70, r71, r72, r73, r74, r75):
            path = Path(module.__file__)
            parsed = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            groups = sorted(n.name.split("_")[1] for n in ast.walk(parsed)
                            if isinstance(n, ast.FunctionDef) and n.name.startswith("test_g"))
            self.assertEqual(groups, [f"g{n:02d}" for n in range(1, 9)], path.name)
            for name, expected in module.PROTECTED.items():
                if name.startswith("tests/test_r7"):
                    self.assertEqual(_lf_meta(ROOT / name), expected, name)
        r69.TestTrack4Guards("test_g07_protected_files_eof_ast_and_r68_guards_hold").debug()
        r75.RestoreStateGuards("test_g07_untouched_27_protected_files_eof_sqlite_registry_and_prior_guards_hold").debug()

    def test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact(self):
        from tests import test_r75_restore_absent_and_omitted_semantics_contracts as r75

        r75.RestoreStateGuards("test_g08_frozen_three_surfaces_and_normal_roundtrip_baseline_stay_exact").debug()
