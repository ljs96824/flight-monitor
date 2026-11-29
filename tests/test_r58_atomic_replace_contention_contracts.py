"""R58: retry publication, never the mutation or serialization preceding it."""
import ast
from contextlib import contextmanager
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import atomic_json_store as store


ROOT = Path(__file__).resolve().parents[1]
SID = "123e4567-e89b-12d3-a456-426614174011"
TEXT = "第一行\nsecond line\n"
EXTRA = {
    "analyzer.py": (562144, "96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949"),
    "mixed_cabin.py": (12079, "cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2"),
    "tests/test_r57_mixed_cabin_date_and_price_safety_contracts.py": (20742, "fa31e54e450dee838f1891cb2dacf3c9ea0f664fa18efac5964da4f778185ead"),
}
SOURCE_LOCKS = {
    "_check_nesting": "cead993e596a61acd1d69ff26da254ca5c03891c258c34e84656f46eadb68c53",
    "check_json_nesting": "f5e640ae952bc4b65e03f3a48d1ecbb3d11ba29bc3238442e8c514270cb227c0",
    "_has_lone_surrogate": "fc5e305a973a391cd1cb85d428239ab675a4b0a3f6e7c915ba66f87c188c7ed9",
    "replace_lone_surrogates": "71fb4cd8dde060c8a44715ba48c358e42de111a7ed6476e870041d995103d5bd",
    "parse_json_text": "5b527a86060f75384aa3dce13f5c80b8f27ae57363074639426b6256f99c13cd",
    "read_json": "73ad21f84521da078365cb4703cd8db55e42bb72202e7aa6a4252d298bdf02a5",
    "update_json": "78f415d4292bf9b893aaaab9b76573ea32d9c45a5405cd200d452b7ba07e6b02",
}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _success(case, function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except Exception as exc:
        case.fail(f"{function.__qualname__}: unexpected {type(exc).__name__}: {exc}")


@contextmanager
def _blocked(count):
    original = os.replace
    attempts = []

    def replace(src, dst):
        attempts.append((src, dst))
        if len(attempts) <= count:
            raise PermissionError(errno.EACCES, "target in use")
        return original(src, dst)

    with patch.object(store.os, "replace", replace), patch.object(store.time, "sleep") as sleep:
        yield attempts, sleep


def _writers(path):
    return ((store.update_json, (path, lambda _: {"new": 1})),
            (store.write_text_atomic, (path, TEXT)))


class TestTrack1ReplaceRetryScheduleAndSingleWrite(unittest.TestCase):
    def test_g01_retry_budget_capped_backoff_schedule_and_dynamic_knobs(self):
        helper = getattr(store, "_replace_with_retry", None)
        self.assertTrue(callable(helper))
        self.assertEqual((store.ATOMIC_REPLACE_RETRIES, store.ATOMIC_REPLACE_RETRY_DELAY_SECONDS,
                          getattr(store, "ATOMIC_REPLACE_MAX_DELAY_SECONDS", None)), (12, 0.05, 0.25))
        for winerror in (None, 5, 32):
            exc = PermissionError(errno.EACCES, "denied")
            if winerror is not None:
                exc.winerror = winerror
            with patch.object(store.os, "replace", side_effect=exc) as replace, patch.object(store.time, "sleep") as sleep:
                with self.assertRaises(PermissionError) as raised:
                    helper(Path("source"), Path("target"))
            self.assertIs(raised.exception, exc)
            self.assertEqual(replace.call_count, 13)
            delays = [c.args[0] for c in sleep.call_args_list]
            self.assertEqual(delays, [0.05 * n for n in range(1, 5)] + [0.25] * 8)
            self.assertAlmostEqual(sum(delays), 2.50)
        for retries, base, cap, expected in ((3, 0.125, 0.2, [0.125, 0.2, 0.2]),
                                              (-1, 0.1, 0.2, []), (2, -1, 1, [0, 0]), (1, 1, -1, [0])):
            with (patch.object(store, "ATOMIC_REPLACE_RETRIES", retries),
                  patch.object(store, "ATOMIC_REPLACE_RETRY_DELAY_SECONDS", base),
                  patch.object(store, "ATOMIC_REPLACE_MAX_DELAY_SECONDS", cap),
                  patch.object(store.os, "replace", side_effect=PermissionError) as replace,
                  patch.object(store.time, "sleep") as sleep):
                with self.assertRaises(PermissionError):
                    helper(Path("source"), Path("target"))
                self.assertEqual(replace.call_count, len(expected) + 1)
                self.assertEqual([c.args[0] for c in sleep.call_args_list], expected)

    def test_g02_update_json_survives_extended_permission_denials_without_rerunning_mutator_or_rewriting_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.with_suffix(".json.lock").write_bytes(b"\0")  # Exclude initial lock-file fsync.
            for k in (3, 6, 12):
                path.write_text('{"n":0}', encoding="utf-8")
                mutate = Mock(side_effect=lambda old: {"n": old["n"] + 1, "text": TEXT})
                with (_blocked(k) as (calls, sleep), patch.object(store, "safe_log") as log,
                      patch.object(store.json, "dump", wraps=json.dump) as serialize,
                      patch.object(store.os, "fsync", wraps=os.fsync) as sync):
                    result = _success(self, store.update_json, path, mutate)
                mutate.assert_called_once_with({"n": 0})
                serialize.assert_called_once()
                sync.assert_called_once()
                log.assert_not_called()
                self.assertEqual(result, {"n": 1, "text": TEXT})
                self.assertEqual(_read(path), result)
                self.assertEqual((len(calls), len(set(calls)), sleep.call_count), (k + 1, 1, k))
                self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_g03_write_text_atomic_survives_extended_permission_denials_with_exact_platform_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, reference = (Path(tmp) / n for n in ("state.txt", "expected.txt"))
            reference.write_text(TEXT, encoding="utf-8")
            for k in (3, 6, 12):
                path.write_text("before", encoding="utf-8")
                with _blocked(k) as (calls, sleep), patch.object(store.os, "fsync", wraps=os.fsync) as sync:
                    _success(self, store.write_text_atomic, path, TEXT)
                sync.assert_called_once()
                self.assertEqual(path.read_bytes(), reference.read_bytes())
                self.assertEqual((len(calls), len(set(calls)), sleep.call_count), (k + 1, 1, k))
                self.assertEqual(list(path.parent.glob("*.tmp")), [])


class TestTrack2FailClosedAndErrorClassification(unittest.TestCase):
    def test_g04_exhausted_permission_retries_keep_previous_bytes_clean_temp_and_log_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_bytes(b'{"old":1}\n')
            for fn, args in _writers(path):
                with _blocked(13) as (calls, sleep), patch.object(store, "safe_log") as log:
                    with self.assertRaises(PermissionError):
                        fn(*args)
                self.assertEqual((len(calls), sleep.call_count), (13, 12))
                self.assertEqual(path.read_bytes(), b'{"old":1}\n')
                self.assertEqual(list(path.parent.glob("*.tmp")), [])
                if fn is store.update_json:
                    log.assert_called_once()
                    self.assertIn(f"[JSON存储] 写入失败 path={path} ", log.call_args.args[0])
                else:
                    log.assert_not_called()

    def test_g05_non_permission_oserrors_fail_immediately_while_permission_errors_retry_full_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            for fn, args in _writers(path):
                path.write_bytes(b'{"old":1}')
                for exc in (OSError(errno.ENOSPC, "full"), OSError(errno.EIO, "io"),
                            OSError(errno.EXDEV, "cross-device"), FileNotFoundError(errno.ENOENT, "missing")):
                    with (patch.object(store.os, "replace", side_effect=exc) as replace,
                          patch.object(store.time, "sleep") as sleep, patch.object(store, "safe_log")):
                        with self.assertRaises(type(exc)) as raised:
                            fn(*args)
                    self.assertIs(raised.exception, exc)
                    replace.assert_called_once()
                    sleep.assert_not_called()
                    self.assertEqual(path.read_bytes(), b'{"old":1}')
                    self.assertEqual(list(path.parent.glob("*.tmp")), [])
                with _blocked(5) as (calls, sleep):
                    _success(self, fn, *args)
                self.assertEqual((len(calls), sleep.call_count), (6, 5))
                self.assertNotEqual(path.read_bytes(), b'{"old":1}')

    def test_g06_locked_temp_unlink_error_never_masks_exhausted_replace_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_bytes(b'{"old":1}')
            for fn, args in _writers(path):
                errors = [PermissionError(errno.EACCES, f"replace {i}") for i in range(13)]
                with (patch.object(store.os, "replace", side_effect=errors) as replace,
                      patch.object(store.time, "sleep"), patch.object(store, "safe_log"),
                      patch.object(Path, "unlink", side_effect=PermissionError("cleanup denied")) as cleanup):
                    with self.assertRaises(PermissionError) as raised:
                        fn(*args)
                self.assertEqual(replace.call_count, 13)
                self.assertIs(raised.exception, errors[-1])
                cleanup.assert_called_once_with(missing_ok=True)
                self.assertEqual(path.read_bytes(), b'{"old":1}')


class TestTrack3CallerAndRealReaderContention(unittest.TestCase):
    def test_g07_production_callers_survive_four_consecutive_replace_denials_without_lost_writes(self):
        import main
        import plan_tracker
        import request_cache
        import subscription_attempts
        from subscription_repository import LOCAL_OWNER_ID, SubscriptionRepository

        def publish(fn, *args, **kwargs):
            with _blocked(4) as (calls, sleep):
                result = _success(self, fn, *args, **kwargs)
            self.assertEqual((len(calls), len(set(calls)), sleep.call_count), (5, 1, 4), fn.__name__)
            return result

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "subscriptions.json"
            before = {"subscription_id": SID, "label": "old"}
            sub.write_text(json.dumps([before]), encoding="utf-8")
            saved = publish(SubscriptionRepository(sub).update, LOCAL_OWNER_ID, SID, {"label": "edited"})
            self.assertEqual(saved["label"], "edited")
            self.assertEqual(_read(sub), [saved])
            stamp = "2026-09-01T01:02:03+00:00"
            ok = publish(subscription_attempts.record_subscription_attempt, SID, status="collected",
                         at=stamp, holder_round_id="r58", entrypoint="test", path=sub)
            self.assertTrue(ok)
            rows = _read(sub)
            self.assertEqual(len(rows), 1)
            attempt = rows[0].pop("last_attempt")
            self.assertEqual(rows, [saved])
            self.assertEqual((attempt["status"], attempt["holder_round_id"], attempt["entrypoint"]),
                             ("collected", "r58", "test"))

            key = ("juhe", "PVG", "KIX", "2026-12-01", "1", "economy")
            data = {"flights": [{"flight_no": "MU501", "price": 1280}]}
            with patch.object(request_cache, "_disabled_persistent_dirs", set()) as disabled:
                publish(request_cache._write_persistent, key, data, root / "cache", fetched_at=stamp)
                self.assertFalse(disabled)
            cache = _read(request_cache._cache_path(key, root / "cache"))
            self.assertEqual((cache["key"], cache["fetched_at"], cache["result"]), (list(key), stamp, data))

            uploads = []
            def upload(path):
                uploads.append(_read(path))
                return True

            with (patch.object(main, "PAGE_PAYLOADS_DIR", root / "pages"),
                  patch.object(main, "_pythonanywhere_user", return_value="offline"),
                  patch.object(main, "_upload_payload_to_pythonanywhere", side_effect=upload) as hook):
                receipt = publish(main._save_result_for_page, SID, "<p>new</p>", {"value": 42})
            page = root / "pages" / f"{SID}.json"
            hook.assert_called_once_with(page)
            self.assertTrue(receipt["local_saved"])
            self.assertEqual(uploads, [_read(page)])
            self.assertEqual((uploads[0]["subscription_id"], uploads[0]["html"], uploads[0]["payload"]),
                             (SID, "<p>new</p>", {"value": 42}))

            plans = [{"label": "方案A", "main_flight": {"flight_no": "KN5978", "price": 527}}]
            archive = publish(plan_tracker.save_pushed_plans, SID, plans, data_dir=root / "plans")
            self.assertEqual(_read(root / "plans" / f"{SID}.json"), archive)
            self.assertEqual(archive["last_pushed"]["plan_a"]["flight_no"], "KN5978")
            self.assertFalse(list(root.rglob("*.tmp")))

    def test_g08_real_unlocked_reader_holding_target_past_legacy_budget_does_not_lose_atomic_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            for fn, args in _writers(path):
                path.write_bytes(b'{"old":1}')
                opened, replacing = threading.Event(), threading.Event()
                observed, errors, attempts = [], [], []
                original = os.replace

                def reader():
                    try:
                        with path.open("r", encoding="utf-8") as f:
                            opened.set()
                            if not replacing.wait(5):
                                raise TimeoutError("writer never attempted replace")
                            time.sleep(0.25)
                            observed.append(f.read())
                    except Exception as exc:
                        errors.append(repr(exc))

                def counted(src, dst):
                    attempts.append(dst)
                    replacing.set()
                    return original(src, dst)

                thread = threading.Thread(target=reader)
                thread.start()
                try:
                    self.assertTrue(opened.wait(5), errors)
                    with patch.object(store.os, "replace", counted):
                        _success(self, fn, *args)
                finally:
                    replacing.set()
                    thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(observed, ['{"old":1}'])
                if os.name == "nt":
                    self.assertGreaterEqual(len(attempts), 2)
                self.assertEqual(_read(path) if fn is store.update_json else path.read_text(encoding="utf-8"),
                                 {"new": 1} if fn is store.update_json else TEXT)
                self.assertFalse(list(path.parent.glob("*.tmp")))
            self.assertGreaterEqual(store.ATOMIC_REPLACE_RETRIES, 12)


class TestTrack4Guards(unittest.TestCase):
    def test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact(self):
        from tests import test_r57_mixed_cabin_date_and_price_safety_contracts as r57

        r57.TestTrack4Guards("test_g09_protected_files_scoped_ast_locks_and_module_constants_are_exact").debug()
        for path, expected in EXTRA.items():
            b = (ROOT / path).read_text(encoding="utf-8").encode("utf-8")
            self.assertEqual((len(b), sha256(b).hexdigest()), expected, path)
        src = (ROOT / "atomic_json_store.py").read_text(encoding="utf-8")
        self.assertEqual(len(src) - len(src.rstrip("\n")), 1)
        nodes = {n.name: n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
        for name, expected in SOURCE_LOCKS.items():
            self.assertEqual(sha256(ast.get_source_segment(src, nodes[name]).encode("utf-8")).hexdigest(),
                             expected, name)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        from tests import test_r57_mixed_cabin_date_and_price_safety_contracts as r57

        r57.TestTrack4Guards("test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()


if __name__ == "__main__":
    unittest.main()
