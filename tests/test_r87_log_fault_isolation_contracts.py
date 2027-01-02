"""SUP-03: diagnostic output must not replace a round's result or original error."""

from contextlib import ExitStack, contextmanager, redirect_stdout
import errno
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import api_usage
import atomic_json_store as store
import basket_collect as basket
import basket_sentinel
import log_utils
from tests import test_r81_unbounded_budget_and_above_target_copy_contracts as r81
from tests import test_r83_compensation_fivefold_eligibility_contracts as r83
import main


ROOT = Path(__file__).resolve().parents[1]
CLEANUP = ("reset_current_round", "print_request_cache_stats", "deactivate_collection_plan",
           "log_retention_dry_run")


def _capture(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs), None
    except BaseException as exc:
        return None, exc


def _closed_stream():
    stream = io.StringIO()
    stream.close()
    return stream


def _broken_stream(error):
    stream = Mock(spec=io.StringIO)
    stream.write.side_effect = error
    return stream


@contextmanager
def _streams(stdout):
    streams = SimpleNamespace(stdout=stdout, stderr=io.StringIO())

    def emit(text):
        print(text, file=streams.stdout)

    with (patch.object(log_utils, "sys", streams),
          patch.object(log_utils, "print", emit, create=True),
          patch.object(log_utils, "_round_log_state", None)):
        yield streams


def _fail_diagnostic(text):
    # Allow successful setup and progress messages; fail only the diagnostic sites.
    if str(text).startswith(("[篮子失败]", "[篮子完成]", "[轮档失败]", "[处理失败]", "[sync]", "Traceback")):
        raise OSError("logger dead")


def _round_mocks(stack, module):
    names = (*CLEANUP, "start_request_cache_round", "activate_collection_plan", "set_current_round",
             "build_collection_plan", "start_round_log_archive", "end_round_log_archive", "safe_log")
    mocks = {name: stack.enter_context(patch.object(module, name)) for name in names}
    mocks["build_collection_plan"].return_value.execute.return_value = SimpleNamespace(
        ledger_degraded=False, actual_requests=0, outcomes=()
    )
    mocks["end_round_log_archive"].side_effect = OSError("close failed")
    stack.enter_context(patch("round_cleanup.safe_log", side_effect=OSError("logger dead")))
    return mocks


@contextmanager
def _main_round():
    with ExitStack() as stack:
        calls = _round_mocks(stack, main)
        calls["safe_log"].side_effect = OSError("logger dead")
        stack.enter_context(patch.object(main, "print", side_effect=_fail_diagnostic, create=True))
        stack.enter_context(patch.object(main.logging, "error", side_effect=OSError("console broken")))
        stack.enter_context(patch.object(main.logging, "info"))
        stack.enter_context(patch.object(main, "_collection_plan_log_options", return_value={}))
        calls["_log_subscription_failure"] = stack.enter_context(patch.object(main, "_log_subscription_failure"))
        yield calls


class LogFaultIsolationContracts(unittest.TestCase):
    def test_g01_safe_log_and_safe_log_json_isolate_ordinary_stream_io_errors_while_preserving_archive_boundary_propagation(self):
        streams = [_broken_stream(exc) for exc in (BrokenPipeError(), OSError(errno.ENOSPC, "full"),
                                                    OSError(errno.EINVAL, "invalid"))]
        for stream in [*streams, _closed_stream()]:
            with _streams(stream):
                _, exc = _capture(log_utils.safe_log, "token=sec123 a@b.com")
                self.assertIsNone(exc, msg=repr(stream))
                _, exc = _capture(log_utils.safe_log_json, "[诊断] ", {"api_key": "sec123"})
                self.assertIsNone(exc, msg=repr(stream))

        for strict in (False, True):
            fault = OSError("fallback failed")
            with _streams(_broken_stream([UnicodeEncodeError("ascii", "价", 0, 1, "encoding"), fault])):
                _, exc = _capture(log_utils.safe_log, "价", strict_io=strict)
            self.assertIs(exc, fault if strict else None, msg=f"fallback strict={strict}")

        for marker in ("start", "end"):
            for operation in ("write", "flush"):
                error = OSError(f"{marker} {operation}")
                archive = Mock(closed=False)
                stdout = io.StringIO()
                with (tempfile.TemporaryDirectory() as root, _streams(stdout) as streams,
                      patch.object(Path, "open", return_value=archive)):
                    stderr = streams.stderr
                    if marker == "end":
                        log_utils.start_round_log_archive("r87", root_dir=root)
                    getattr(archive, operation).side_effect = error
                    if marker == "start":
                        _, exc = _capture(log_utils.start_round_log_archive, "r87", root_dir=root)
                    else:
                        _, exc = _capture(log_utils.end_round_log_archive)
                    self.assertIs(exc, error, msg=str(error))
                    self.assertIs(streams.stdout, stdout)
                    self.assertIs(streams.stderr, stderr)
                    self.assertIsNone(log_utils._round_log_state)
                    archive.close.assert_called_once_with()

    def test_g02_atomic_json_store_api_usage_and_basket_sentinel_preserve_original_exceptions_under_broken_stdout(self):
        for stream in (_broken_stream(BrokenPipeError()), _closed_stream()):
            with tempfile.TemporaryDirectory() as tmp, redirect_stdout(stream):
                root = Path(tmp)
                bad = root / "bad.json"
                bad.write_bytes(b"{bad")
                _, exc = _capture(store.read_json, bad)
                self.assertIsInstance(exc, store.JsonStoreReadError, msg=repr(stream))
                self.assertIsInstance(exc.__cause__, json.JSONDecodeError)
                self.assertEqual(bad.read_bytes(), b"{bad")

                target = root / "state.json"
                denied = PermissionError("denied")
                with (patch.object(store, "ATOMIC_REPLACE_RETRIES", 0),
                      patch.object(store.os, "replace", side_effect=denied)):
                    _, exc = _capture(store.update_json, target, lambda _: {})
                self.assertIs(exc, denied)

                nested = []
                for _ in range(store.MAX_JSON_NESTING):
                    nested = [nested]
                _, depth_error = _capture(store._check_nesting, nested)
                self.assertIsInstance(depth_error, ValueError)
                with patch.object(store, "_check_nesting", side_effect=depth_error):
                    _, exc = _capture(store.update_json, target, lambda _: nested)
                self.assertIs(exc, depth_error)
                self.assertFalse(target.exists())

                original = OSError("replace failed")
                with (patch.object(basket_sentinel.os, "replace", side_effect=original),
                      patch.object(Path, "unlink", side_effect=OSError("unlink failed")) as unlink):
                    _, exc = _capture(basket_sentinel._write_state, target, {"status": "ok"})
                self.assertIs(exc, original)
                unlink.assert_called_once()
                with patch.object(api_usage, "_conflict_log_lock", side_effect=OSError("audit failed")):
                    self.assertEqual(_capture(api_usage._append_audit_row, root / "audit.jsonl", {}), (False, None))

    def test_g03_basket_teardown_log_faults_never_skip_round_cleanup_or_archive_close_or_mask_primary_and_cleanup_errors(self):
        settings = {"research_basket_strategy": "legacy", "source_quota_budget": {},
                    "source_quota_low_remaining_threshold": 1}
        for primary in (RuntimeError("body boom"), KeyboardInterrupt(), SystemExit(3), None):
            first_cleanup = OSError("ledger fail")
            with ExitStack() as stack:
                calls = _round_mocks(stack, basket)
                calls["safe_log"].side_effect = _fail_diagnostic
                calls["build_collection_plan"].return_value.execute.side_effect = primary
                calls["print_request_cache_stats"].side_effect = first_cleanup
                stack.enter_context(patch.multiple(
                    basket, load_or_create_state=Mock(return_value={"revision": 1}),
                    renew_expired_queues=Mock(return_value=False), _basket_requests=Mock(return_value=[]),
                    reset_request_cache=Mock(), load_usage_strict=Mock(return_value={}),
                    usage_snapshot=Mock(return_value={}), BASKET_ROUTES=(),
                    count_observations_for_round=Mock(side_effect=OSError("count failed")),
                ))
                _, exc = _capture(basket._run_basket_locked, settings=settings)
            self.assertIs(exc, primary if primary is not None else first_cleanup, msg=repr(primary))
            for name in CLEANUP:
                self.assertEqual(calls[name].call_count, 1, msg=f"{primary!r}: {name}")
            calls["end_round_log_archive"].assert_called_once_with(status="interrupted" if primary else "partial")
        with patch.multiple(basket, configure_stdio_utf8=Mock(), _load_environment=Mock(),
                            run_basket=Mock(side_effect=RuntimeError("bootstrap")),
                            safe_log=Mock(side_effect=OSError("logger dead"))):
            self.assertEqual(_capture(basket.main, []), (1, None))

    def test_g04_basket_blocked_early_exits_and_conflict_handler_isolate_log_and_archive_close_faults(self):
        for reason, start_failed in (("research_runtime_disabled", False), ("research_hard_gate", False),
                                     ("research_state_conflict", False), ("research_runtime_disabled", True)):
            state = {"revision": 1}
            prepare = Mock(return_value=(state, [], {"ready": False}, {}))
            if reason == "research_state_conflict":
                prepare.side_effect = basket.ResearchStateConflict("collision")
            stdout = io.StringIO()
            broken = OSError("log stream broken")
            archive = Mock(closed=False)
            start = Mock(wraps=log_utils.start_round_log_archive)
            if start_failed:
                start.side_effect = broken

            def close(**kwargs):
                archive.write.side_effect = broken
                log_utils.end_round_log_archive(**kwargs)

            end = Mock(side_effect=close)
            with (tempfile.TemporaryDirectory() as tmp, _streams(stdout) as streams,
                  patch.object(Path, "open", return_value=archive),
                  patch.multiple(basket, load_or_create_state=Mock(return_value=state),
                                 research_runtime_enabled=Mock(return_value=reason != "research_runtime_disabled"),
                                 _prepare_research_basket=prepare, safe_log=Mock(side_effect=broken),
                                 start_round_log_archive=start, end_round_log_archive=end)):
                stderr = streams.stderr
                result, exc = _capture(basket._run_basket_locked, state_path=Path(tmp) / "basket.json",
                                       settings={"research_basket_strategy": "cohort_v2"})
                self.assertIsNone(exc, msg=reason)
                self.assertEqual((result["status"], result["reason"]), ("blocked", reason))
                if start_failed:
                    end.assert_not_called()
                else:
                    end.assert_called_once_with(status="blocked")
                    archive.close.assert_called_once_with()
                self.assertIs(streams.stdout, stdout)
                self.assertIs(streams.stderr, stderr)
                self.assertIsNone(log_utils._round_log_state)

    def test_g05_main_single_subscription_failure_handler_and_teardown_isolate_ordinary_log_faults_while_preserving_handler_and_primary_exceptions(self):
        sub = {"id": "r87", "origin": "SHA", "destination": "OSA", "depart_date": "2026-12-01",
               "origin_airports": ["PVG"], "destination_airports": ["KIX"]}
        phase_error = RuntimeError("phase boom")
        escaped = OSError("handler fail")
        primary = KeyboardInterrupt()
        first_cleanup = OSError("stats fail")
        for phase, handler, stats, expected, status in (
            (phase_error, None, None, None, "failed"),
            (phase_error, escaped, first_cleanup, escaped, "failed"),
            (primary, None, first_cleanup, primary, "failed"),
            (None, None, first_cleanup, first_cleanup, "partial"),
            (None, None, None, None, None),
        ):
            with (_main_round() as calls,
                  patch.multiple(main, get_constraint_epoch_boundary=Mock(return_value=None),
                                 get_constraint_history_limit=Mock(return_value=14),
                                 constraint_fingerprint=Mock(return_value="f" * 16),
                                 build_default_sources=Mock(return_value=([], [])),
                                 FlightAggregator=Mock(return_value=SimpleNamespace(last_source_errors=[])),
                                 _return_phase_context=Mock(return_value=object()),
                                 _process_return_phase=Mock(side_effect=phase, return_value=True))):
                if status is None:
                    calls["start_round_log_archive"].side_effect = OSError("start failed")
                if handler:
                    main.print.side_effect = None  # exercise logging.error independently
                calls["_log_subscription_failure"].side_effect = handler
                calls["print_request_cache_stats"].side_effect = stats
                result, exc = _capture(main._process_subscription_locked, sub, ensure_db=False,
                                       preflight_result={"skip": False}, collection_round_id="r87")
                main._process_return_phase.assert_called_once()
            self.assertIs(exc, expected, msg=f"phase={phase!r}, handler={handler!r}")
            if expected is None:
                self.assertIs(result, phase is None)
            self.assertEqual(calls["_log_subscription_failure"].call_count, int(phase is phase_error))
            for name in CLEANUP:
                self.assertEqual(calls[name].call_count, 1, msg=name)
            if status is None:
                calls["end_round_log_archive"].assert_not_called()
            else:
                calls["end_round_log_archive"].assert_called_once_with(status=status)

    def test_g06_main_batch_round_and_run_cli_isolate_diagnostic_log_faults_preserving_continuation_outcome_sink_and_exit_codes(self):
        subs = [{"id": "first"}, {"id": "second"}]
        for scenario in ("sync", "console", "start", "interrupt"):
            primary = SystemExit(3) if scenario == "interrupt" else None
            process = Mock(side_effect=[RuntimeError("subscription"), True])
            sink = {}
            with (_main_round() as calls,
                  patch.multiple(main, init_db=Mock(), sync_subscriptions=Mock(side_effect=RuntimeError("sync")),
                                 compensate_pending_notifications=Mock(side_effect=RuntimeError("compensate")),
                                 load_file_subscriptions=Mock(return_value=subs),
                                 evaluate_subscription_preflight=Mock(return_value={"skip": False}),
                                 _process_scheduled_subscription=process, _run_basket_sentinel_for_main=Mock())):
                if scenario == "console":
                    main.logging.error.side_effect = None
                else:
                    main.print.side_effect = None
                if scenario == "start":
                    calls["start_round_log_archive"].side_effect = OSError("start failed")
                calls["build_collection_plan"].return_value.execute.side_effect = primary
                calls["_log_subscription_failure"].side_effect = OSError("failure log")
                token = main._BATCH_OUTCOME_SINK.set(sink)
                try:
                    _, exc = _capture(main._run_locked, sync_remote=True, round_id="r87")
                finally:
                    main._BATCH_OUTCOME_SINK.reset(token)
            self.assertIs(exc, primary, msg=scenario)
            if primary is not None:
                calls["end_round_log_archive"].assert_called_once_with(status="failed")
                process.assert_not_called()
                continue
            self.assertEqual([c.args[0] for c in process.call_args_list], subs, msg=scenario)
            calls["_log_subscription_failure"].assert_called_once()
            self.assertEqual((sink["status"], sink["success"], sink["failed"], sink["exceptions"]),
                             ("partial", 1, 1, 1))
            if scenario != "start":
                calls["end_round_log_archive"].assert_called_once_with(status="partial")

        for status, code in (("missing", 2), ("busy", main.EXIT_SINGLEFLIGHT_BUSY),
                             ("failed", main.EXIT_BATCH_FAILED)):
            missing = main.SubscriptionInputMissing("missing") if status == "missing" else None
            alert = Mock(side_effect=OSError("alert failed"))
            with patch.multiple(main, require_subscriptions_file=Mock(side_effect=missing),
                                run=Mock(return_value={"status": status}), alert_subscription_input_missing=alert,
                                safe_log=Mock(side_effect=OSError("logger dead"))):
                self.assertEqual(_capture(main.run_cli), (code, None), msg=status)
            if missing:
                alert.assert_called_once_with(main.SUBSCRIPTIONS_PATH)
            else:
                alert.assert_not_called()


class LogFaultGuards(unittest.TestCase):
    def test_g07_untouched_protected_modules_ast_locks_round_cleanup_and_no_live_api_sinks_hold(self):
        import test_email_no_live_api_sink as email_sink
        import test_pushplus_no_live_api_sink as push_sink

        for name in ("main.py", "delivery_receipts.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), 1, name)
        email_sink.EmailNoLiveApiSinkContractTest("test_scope_comment_and_first_business_statement_are_exact").debug()
        for name in ("test_gate_is_first_business_statement_and_branch_is_fixed",
                     "test_pushplus_network_gateway_call_graph_is_exact"):
            push_sink.PushPlusNoLiveStaticContractTest(name).debug()

        expected = {
            "round_cleanup.py": (1811, "68adc55da67b67fbaad5418c9c84d50ceccff2d0175f1dba17d3d6a6456eff37"),
            "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
            "request_cache.py": (57721, "fe288a274ffab1200beff4bd886fa050ff5a90b5ec4b14ab79e52edb822e4195"),
            "research_state_store.py": (3349, "6c581b2fdc22fc228b581a21b65224a363b6416ac3eb603ffd748c724e7d9326"),
            "subscription_repository.py": (13893, "504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d"),
        }
        for name, lock in expected.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), sha256(raw).hexdigest()), lock, msg=name)

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
        r81.PriceCopyGuards(
            "test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact"
        ).debug()
