"""R86: an absent JSON file and a stored null have different write contracts."""

import ast
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from atomic_json_store import JsonStoreReadError
from research_state_store import (
    initialize_research_state,
    load_research_state,
    update_research_state,
)
from subscription_repository import LOCAL_OWNER_ID, SubscriptionRepository
from tests import test_r58_atomic_replace_contention_contracts as r58
from tests import test_r81_unbounded_budget_and_above_target_copy_contracts as r81
from tests import test_r83_compensation_fivefold_eligibility_contracts as r83
from tests.test_repository_create_null import (
    EXISTING_ID,
    FORMAT_ERROR,
    NULL_SPELLINGS,
    _lock_then,
    _subscription,
)
import web_form
from web_test_utils import enable_csrf


ROOT = Path(__file__).resolve().parents[1]
BAD_ROOT = "研究篮子状态根节点不是对象"
ABSENT = "研究篮子状态不存在"
NULL = b"null\n"


def _write_null(path):
    path.write_bytes(NULL)


class JsonNullContracts(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.directory / "basket_state.json"
        self.path = self.directory / "subscriptions.json"
        self.repo = SubscriptionRepository(self.path)

    def assert_disk(self, path, expected, case):
        if expected is None:
            self.assertFalse(path.exists(), case)
        else:
            self.assertEqual(path.read_bytes(), expected, case)
        self.assertEqual(list(self.directory.glob("*.tmp")), [], case)

    def assert_format_error(self, call, case, raw=NULL):
        with self.assertRaises(ValueError, msg=case) as caught:
            call()
        self.assertEqual(str(caught.exception), FORMAT_ERROR, case)
        self.assert_disk(self.path, raw, case)

    def test_g01_initialize_research_state_rejects_json_null_spellings_without_silent_reset_while_creating_missing_file(self):
        initial = {"version": 1, "revision": 9, "items": ["new"]}
        for raw in (*NULL_SPELLINGS, b"[]", b"0", b"false", b'"{}"'):
            self.state.write_bytes(raw)
            with self.assertRaises(JsonStoreReadError, msg=repr(raw)) as caught:
                initialize_research_state(self.state, initial)
            self.assertEqual(str(caught.exception), f"{BAD_ROOT}: {self.state}", repr(raw))
            self.assert_disk(self.state, raw, repr(raw))

        self.state.unlink()
        created = initialize_research_state(self.state, initial)
        self.assertEqual(created, {"version": 2, "revision": 0, "items": ["new"]})
        self.assertEqual(load_research_state(self.state), created)
        for version in (1, 2):
            prior = {"version": version, "revision": 3, "items": ["existing"]}
            self.state.write_text(json.dumps(prior), encoding="utf-8")
            result = initialize_research_state(self.state, initial)
            self.assertEqual(result, dict(prior, version=2), f"v{version}")
            self.assertEqual(load_research_state(self.state), result, f"v{version}")

    def test_g02_research_state_lock_time_null_race_and_update_cas_distinguish_null_from_absent(self):
        with _lock_then(_write_null), self.assertRaises(JsonStoreReadError) as caught:
            initialize_research_state(self.state, {})
        self.assertEqual(str(caught.exception), f"{BAD_ROOT}: {self.state}")
        self.assert_disk(self.state, NULL, "null before initialize")

        self.state.write_bytes(b'{"version": 2, "revision": 3}')
        with _lock_then(Path.unlink):
            created = initialize_research_state(self.state, {"revision": 5})
        self.assertEqual(created, {"version": 2, "revision": 0})
        self.assertEqual(load_research_state(self.state), created)

        mutate = Mock()
        self.state.write_bytes(NULL)
        with self.assertRaises(JsonStoreReadError) as caught:
            update_research_state(self.state, 0, mutate)
        self.assertEqual(str(caught.exception), f"{BAD_ROOT}: {self.state}")
        self.assert_disk(self.state, NULL, "stored null")
        self.state.unlink()
        with _lock_then(_write_null), self.assertRaises(JsonStoreReadError) as caught:
            update_research_state(self.state, 0, mutate)
        self.assertEqual(str(caught.exception), f"{BAD_ROOT}: {self.state}")
        self.assert_disk(self.state, NULL, "null before CAS")
        self.state.unlink()
        with self.assertRaises(JsonStoreReadError) as caught:
            update_research_state(self.state, 0, mutate)
        self.assertEqual(str(caught.exception), f"{ABSENT}: {self.state}")
        self.assert_disk(self.state, None, "missing before CAS")
        mutate.assert_not_called()

    def writes(self, owner, mutate):
        return (
            ("update", lambda: self.repo.update(owner, EXISTING_ID, {"status": "paused"}), None),
            ("mutate", lambda: self.repo.mutate(owner, EXISTING_ID, mutate), None),
            ("delete", lambda: self.repo.delete(owner, EXISTING_ID), False),
        )

    def test_g03_subscription_repository_update_and_mutate_reject_json_null_without_masking_as_missing(self):
        mutate = Mock()
        for name, call, _ in self.writes(LOCAL_OWNER_ID, mutate)[:2]:
            for raw in NULL_SPELLINGS:
                self.path.write_bytes(raw)
                self.assert_format_error(call, f"{name}: {raw!r}", raw)
            self.path.unlink()
            self.assertIsNone(call(), name)
            self.assert_disk(self.path, None, name)
        self.path.write_bytes(NULL)
        for name, call, _ in self.writes("different-owner", mutate)[:2]:
            self.assertIsNone(call(), name)
            self.assert_disk(self.path, NULL, name)
        mutate.assert_not_called()

    def test_g04_subscription_repository_delete_rejects_json_null_while_preserving_missing_file_false(self):
        for raw in NULL_SPELLINGS:
            self.path.write_bytes(raw)
            self.assert_format_error(
                lambda: self.repo.delete(LOCAL_OWNER_ID, EXISTING_ID), f"delete: {raw!r}", raw
            )
        self.assertIs(self.repo.delete("different-owner", EXISTING_ID), False)
        self.assert_disk(self.path, NULL_SPELLINGS[-1], "wrong owner")
        self.path.unlink()
        self.assertIs(self.repo.delete(LOCAL_OWNER_ID, EXISTING_ID), False)
        self.assert_disk(self.path, None, "missing file")
        other = json.dumps([_subscription("123e4567-e89b-12d3-a456-426614174231")]).encode("utf-8")
        self.path.write_bytes(other)
        self.assertIs(self.repo.delete(LOCAL_OWNER_ID, EXISTING_ID), False)
        self.assert_disk(self.path, other, "absent id")

    def test_g05_subscription_repository_lock_time_races_and_deepcopy_sentinel_survival(self):
        mutate = Mock()
        for name, call, missing in self.writes(LOCAL_OWNER_ID, mutate):
            self.assertFalse(self.path.exists(), name)
            with _lock_then(_write_null):
                self.assert_format_error(call, f"{name}: created under lock")
            self.path.write_text(json.dumps([_subscription(EXISTING_ID)]), encoding="utf-8")
            with _lock_then(Path.unlink):
                self.assertIs(call(), missing, name)
            self.assert_disk(self.path, None, f"{name}: removed under lock")
        mutate.assert_not_called()

    def test_g06_web_edit_toggle_quick_update_and_delete_race_refuse_json_null_without_false_deleted_copy_or_side_effects(self):
        self.enterContext(patch.dict(web_form.app.config, TESTING=True))
        self.enterContext(patch.object(web_form, "SUBSCRIPTIONS_PATH", self.path))
        self.enterContext(patch.object(web_form, "build_subscription", return_value=_subscription()))
        start = self.enterContext(patch.object(web_form, "start_background_collection"))
        handshake = self.enterContext(patch.object(web_form, "_remember_startup_handshake"))
        client = web_form.app.test_client()
        enable_csrf(client)

        for page in ("full", "quick"):
            form = {"form_page": page, "subscription_index": EXISTING_ID}
            self.path.write_bytes(NULL)
            response = client.post("/subscribe", data=form)
            self.assertEqual(response.status_code, 400, page)
            body = response.get_data(as_text=True)
            self.assertIn(FORMAT_ERROR, body, page)
            self.assertNotIn("订阅已删除", body, page)
            self.assert_disk(self.path, NULL, page)
            self.path.unlink()
            response = client.post("/subscribe", data=form)
            self.assertEqual(response.status_code, 400, page)
            self.assertIn("订阅已删除", response.get_data(as_text=True), page)
            self.assert_disk(self.path, None, page)

        for action, fields in (
            ("toggle", {}),
            ("quick-update", {"field": "refund_flexibility", "value": "preferred"}),
        ):
            url = f"/subscriptions/{EXISTING_ID}/{action}"
            self.path.write_bytes(NULL)
            self.assert_format_error(lambda: client.post(url, data=fields), action)
            self.path.unlink()
            self.assertEqual(client.post(url, data=fields).status_code, 404, action)
            self.assert_disk(self.path, None, action)

        def delete():
            return client.post(f"/subscription/{EXISTING_ID}/delete", data={"confirm_delete": "yes"})

        # The repository's get uses its own lock; only the subsequent update_json is intercepted.
        stored = json.dumps([_subscription(EXISTING_ID)])
        self.path.write_text(stored, encoding="utf-8")
        with _lock_then(_write_null):
            self.assert_format_error(delete, "delete after valid get")
        self.path.write_text(stored, encoding="utf-8")
        with _lock_then(Path.unlink):
            self.assertEqual(delete().status_code, 404)
        self.assert_disk(self.path, None, "delete after unlink")
        start.assert_not_called()
        handshake.assert_not_called()


class JsonNullGuards(unittest.TestCase):
    def test_g07_untouched_protected_modules_ast_locks_r58_update_json_lock_and_no_live_api_sinks_hold(self):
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
            "atomic_json_store.py": (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71"),
            "sync_subscriptions.py": (9704, "e4ae7d2790488b29a894343570653fa3789fd56642e6776efa9618d02cdb956b"),
            "subscription_attempts.py": (4658, "335eb216d269021916a9513f2a9795b26e49262e25149b9ca2bf4fd127d9baba"),
        }
        for name, lock in expected.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), sha256(raw).hexdigest()), lock, name)
        source = (ROOT / "atomic_json_store.py").read_text(encoding="utf-8")
        node, = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "update_json"]
        segment = ast.get_source_segment(source, node)
        self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), r58.SOURCE_LOCKS["update_json"])

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
        r81.PriceCopyGuards(
            "test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact"
        ).debug()
