"""R63: form validation at the preview, persistence and quick-update boundaries."""
import ast
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from werkzeug.datastructures import MultiDict

import config_loader
import web_form as web
from tests import test_r62_comparable_percentile_domestic_baggage_and_redeye_contracts as r62
from web_test_utils import enable_csrf

ROOT, digest = r62.ROOT, r62.digest
r54, r55, r56, r57, r58, r60, r61 = r62.r54, r62.r55, r62.r56, r62.r57, r62.r58, r62.r60, r62.r61

HANDOFFS = {
    "tests/test_r40_same_day_combo_contracts.py": (
        (29469, "57e93660bb27ea80644f261f85b5900826bb0dc4e81c6e563bf6808b53133744"),
        (29254, "ea9cf5d0f69f5feb7f10e4428963d2e51903e8e0b4a187c33cd4eb9afd3775ec"),
        [
            (435, "            (\"web_form.py\", 125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (437, "            (\"form_structure.py\", 53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
        ],
    ),
    "tests/test_r41_legitimate_empty_response_contracts.py": (
        (44871, "0320f4d41a9836b8167daefa5fac2fc11e3d63eb17bad366304e7a20611d88f9"),
        (44656, "5b5c649063973a0db1b124af245d47ef850867e3008257e21c0b9d5b2c41bfe6"),
        [
            (655, "            (\"web_form.py\", 125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (657, "            (\"form_structure.py\", 53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
        ],
    ),
    "tests/test_r51_cross_midnight_window_contracts.py": (
        (18150, "b8f223d42d013605e39f0d0079218c6ea138ef41a59efca35a5008c3dd71cf6c"),
        (17824, "3b5efb85ca1272d7091a14667a4904038a066e77a1d0e13c160c4b76a4d0822e"),
        [
            (30, "    \"web_form.py\": (125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (32, "    \"form_structure.py\": (53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
            (41, "    \"tests/test_r40_same_day_combo_contracts.py\": (29469, \"57e93660bb27ea80644f261f85b5900826bb0dc4e81c6e563bf6808b53133744\"),\n"),
        ],
    ),
    "tests/test_r52_unverified_layover_comfort_contracts.py": (
        (18374, "94c8326206593f64f9cd032f4abe8ff33e89e5e81bc9544a1fdc270461d3110d"),
        (18048, "f4c10fad26106cae723b51a053c37fd7e978a2bfaa9cc64d08d5f0f5c3bdb076"),
        [
            (29, "    \"web_form.py\": (125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (31, "    \"form_structure.py\": (53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
            (40, "    \"tests/test_r40_same_day_combo_contracts.py\": (29469, \"57e93660bb27ea80644f261f85b5900826bb0dc4e81c6e563bf6808b53133744\"),\n"),
        ],
    ),
    "tests/test_r53_http_retry_classification_contracts.py": (
        (18776, "c52dd2b9d692ca55df713be063bcb94ca04c182955cad90d5c5384921877675a"),
        (18450, "f0a698ea6e2a5ca42e1afc57ddeb43a63af6a03b11533408399c12b4da3cefad"),
        [
            (37, "    \"web_form.py\": (125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (39, "    \"form_structure.py\": (53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
            (48, "    \"tests/test_r40_same_day_combo_contracts.py\": (29469, \"57e93660bb27ea80644f261f85b5900826bb0dc4e81c6e563bf6808b53133744\"),\n"),
        ],
    ),
    "tests/test_r54_searchapi_source_contracts.py": (
        (28247, "fe07945b321ebf61160d2de47191979687ae299dbae673c0123c4d464f928017"),
        (27921, "63686ff7836aa81a0dee2473660620130ed8f10636e1629752d1e427b2c5643d"),
        [
            (36, "    \"web_form.py\": (125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (38, "    \"form_structure.py\": (53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
            (49, "    \"tests/test_r40_same_day_combo_contracts.py\": (29469, \"57e93660bb27ea80644f261f85b5900826bb0dc4e81c6e563bf6808b53133744\"),\n"),
        ],
    ),
    "tests/test_r55_cli_exit_and_telemetry_isolation_contracts.py": (
        (26285, "b044e2ab10b0f541e5147f84a102b3dc9e8860f976d22461c21c9175635992e6"),
        (25821, "4ad98c99ffc9c83b6f8c68a24901d45f0817ea7aa9c11b8b8f22adcd47258c1b"),
        [
            (21, "    \"web_form.py\": (125145, \"47f45bc97aa879bfb48e996482f13a504f1d68bc85fc0d893e885ea5b0f9ab1d\"),\n"),
            (23, "    \"form_structure.py\": (53116, \"5b9160c3cec816afeb92bf13dc868f1405c8db1eda3b6bb41479bc399b063882\"),\n"),
            (35, "    \"tests/test_r40_same_day_combo_contracts.py\": (29469, \"57e93660bb27ea80644f261f85b5900826bb0dc4e81c6e563bf6808b53133744\"),\n"),
            (36, "    \"tests/test_r41_legitimate_empty_response_contracts.py\": (44871, \"0320f4d41a9836b8167daefa5fac2fc11e3d63eb17bad366304e7a20611d88f9\"),\n"),
        ],
    ),
    "tests/test_r62_comparable_percentile_domestic_baggage_and_redeye_contracts.py": (
        (38926, "9b4d7eb076c58f0b5e8529d770449c1759bc0536e3f4742ee91c623010e25bbb"),
        (33905, "a31a7094a68038d225feb28a44e93b0b3c4120a56beefd2f56b5967f83d06fd1"),
        [
            (392, "        restored = {}\n"),
            (393, "        modes = set()\n"),
            (394, "        for path, (before, after, insertions) in HANDOFFS.items():\n"),
            (395, "            src = (ROOT/path).read_text(encoding=\"utf-8\")\n"),
            (396, "            lines = src.splitlines(True)\n"),
            (397, "            if digest(src) == before:\n"),
            (398, "                modes.add(\"baseline\")\n"),
            (399, "                for i, line in reversed(insertions):\n"),
            (400, "                    self.assertEqual(lines.pop(i), line, path)\n"),
            (401, "                self.assertEqual(digest(\"\".join(lines)), after, path)\n"),
            (402, "                restored[path] = src\n"),
            (403, "            else:\n"),
            (404, "                modes.add(\"candidate\")\n"),
            (405, "                self.assertEqual(digest(src), after, path)\n"),
            (406, "                for i, line in insertions:\n"),
            (407, "                    lines.insert(i, line)\n"),
            (408, "                restored[path] = \"\".join(lines)\n"),
            (409, "                self.assertEqual(digest(restored[path]), before, path)\n"),
            (410, "        self.assertEqual(len(modes), 1)\n"),
            (411, "        for path, (before, after, insertions) in (*r61.HANDOFFS.items(), *r60.HANDOFFS.items()):\n"),
            (412, "            src = restored[path] if path in restored else (ROOT/path).read_text(encoding=\"utf-8\")\n"),
            (413, "            self.assertEqual(digest(src), after, path)\n"),
            (414, "            lines = src.splitlines(True)\n"),
            (415, "            for i, line in insertions:\n"),
            (416, "                lines.insert(i, line)\n"),
            (417, "            restored[path] = \"\".join(lines)\n"),
            (418, "            self.assertEqual(digest(restored[path]), before, path)\n"),
            (419, "        path = \"tests/test_r58_atomic_replace_contention_contracts.py\"\n"),
            (420, "        old = restored[path].splitlines(keepends=True)\n"),
            (421, "        old.insert(21, '    \"analyzer.py\": (562144, \"96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949\"),\\n')\n"),
            (422, "        self.assertEqual(digest(\"\".join(old)), (16806, \"73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab\"))\n"),
            (423, "        for transfers in (r57.HANDOFFS, r55.HANDOFFS, r54.HANDOFFS):\n"),
            (424, "            for path, (before, after, insertions) in transfers.items():\n"),
            (425, "                src = restored[path] if path in restored else (ROOT / path).read_text(encoding=\"utf-8\")\n"),
            (426, "                self.assertEqual(digest(src), after, path)\n"),
            (427, "                lines = src.splitlines(keepends=True)\n"),
            (428, "                for index, line in insertions:\n"),
            (429, "                    lines.insert(index, line)\n"),
            (430, "                restored[path] = \"\".join(lines)\n"),
            (431, "                self.assertEqual(digest(restored[path]), before, path)\n"),
            (432, "        old_cache = '    \"request_cache.py\": (52429, \"806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea\"),\\n'\n"),
            (433, "        old_r51 = '    \"tests/test_r51_cross_midnight_window_contracts.py\": (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\"),\\n'\n"),
            (434, "        for path, insertions, expected in (\n"),
            (435, "                (\"tests/test_r51_cross_midnight_window_contracts.py\", [(38, old_cache)],\n"),
            (436, "                 (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\")),\n"),
            (437, "                (\"tests/test_r52_unverified_layover_comfort_contracts.py\", [(26, old_r51), (38, old_cache)],\n"),
            (438, "                 (19185, \"caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f\"))):\n"),
            (439, "            lines = restored[path].splitlines(keepends=True)\n"),
            (440, "            for index, line in insertions:\n"),
            (441, "                lines.insert(index, line)\n"),
            (442, "            self.assertEqual(digest(\"\".join(lines)), expected, path)\n"),
            (443, "        r61.TestTrack4Guards(self._testMethodName).debug()\n"),
            (444, "        r60.TestTrack4Guards(self._testMethodName).debug()\n"),
            (445, "        files = {**{k: v for k, v in r55.PROTECTED_FILES.items()\n"),
            (446, "                    if k != \"tests/test_r50_history_window_and_juhe_timestamp_contracts.py\"},\n"),
            (447, "                 \"main.py\": (178961, \"ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3\"),\n"),
            (448, "                 \"domestic_fare_rules.py\": (8262, \"e08504195c70fc3806fe29f6d9aae2505673aaa67e8f446fc9e037a8bbe2539e\"),\n"),
            (449, "                 \"notifier.py\": (665266, \"b3d1c0d57dd9a86dbdbcc05736b486b474db15bc7ef18a6c74b7bb1c302c4bbe\")}\n"),
            (450, "        files.update(r58.EXTRA)\n"),
            (451, "        files[\"atomic_json_store.py\"] = (11481, \"1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71\")\n"),
            (452, "        files[\"price_estimator.py\"] = (24491, \"9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f\")\n"),
            (453, "        files[\"project_time.py\"] = (474, \"075b6a553e6208c657c2281b8ba36ee8b22402c4489f11e6c70253413bca25d5\")\n"),
            (454, "        self.assertEqual(len(files), 29)\n"),
            (455, "        for path, expected in files.items():\n"),
            (456, "            self.assertEqual(digest((ROOT/path).read_text(encoding=\"utf-8\")), expected, path)\n"),
            (457, "        if \"candidate\" in modes:\n"),
            (458, "            scopes = {**r55.SCOPES, **r56.EXTRA_SCOPES, (\"mixed_cabin.py\", None): r57.SOURCE_LOCKS}\n"),
            (459, "            self.assertEqual(sum(map(len, scopes.values())), 67)\n"),
            (460, "        for path, locks in SCOPE_HASHES.items():\n"),
            (461, "            if path == \"price_estimator.py\" or \"candidate\" in modes:\n"),
            (462, "                src = (ROOT/path).read_text(encoding=\"utf-8\")\n"),
            (463, "                nodes = {n.name: n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}\n"),
            (464, "                for name, expected in locks.items():\n"),
            (465, "                    self.assertEqual(digest(ast.get_source_segment(src, nodes[name]))[1], expected, name)\n"),
        ],
    ),
}

SCOPE_HASHES = {
    "web_form.py": {
        "_is_valid_quick_update": "5d27659ebb3c0a349c9cab54efec87a5f94d52791d142d50696befe6424a46aa",
        "update_subscription_preference": "b9040b59bcf840b4e8cf6be7ac9b4baf9ddac32d29d7698cd33d3d9a991e3f76",
        "parse_int": "1232a68eb11953ca7f94bb776c939a303867ec2e8e9d57aa09ea6acc1305ab2f",
        "parse_strict_non_negative_int": "deeb360b191321220b87f2f70e3bf5e8568660559a0f50dd76d29c99d999bc91",
        "parse_count_alias": "e8fb2db431937ceb071e04eef4056b6f78e138028a502b2bbb4c105e861ddbba",
        "parse_short_transfer_limit": "6a40ee28123e832fac13a624b2060be9566c17587b30bcb3ece15cadd9aa458e",
        "_parse_clock_bound": "628b5b72e3a74931d405002369dd7d0c0a7925392a35855bff8725551f7a0716",
        "_normalize_custom_window_pair": "f1e564828b92940b641ee8e20ed9143030a828704d3064a48ad5437fe995d6b2",
        "_parse_iso_calendar_date": "301094a3ba1b8d1c01e7b92b3ecaa6bc7e73e88fa3e7c93028eea72e54879220",
        "precise_window": "17ee3c198fb793e8b30411a2301fa8fe730f37e807aa6a6bcefd54c39d96ea28",
        "early_morning_allowed_from_windows": "f58594db04926544b83c0b0eedce4dee1e31a9b0cd45d0bc2521720bbc98f81c",
        "build_subscription": "2ba7ea206f41d53c0d0d8686be8fcd3c9b81783b5a07bdcb01536af2bcf0e5be",
        "quick_update_subscription": "84a39f85a119063e6ba76914d71d21205586271c9b7ac20bf6f168b4174c10a1"
    },
    "form_structure.py": {
        "_resolve_form_origin": "d8a980fe266ee032553cd387c30a9f78306fc0d7d315c03421ee397df26280b3",
        "_route_summary": "39164ccfd5c846a62a2cf3060fed94e5e8dcef9f00ee750d3dd31f03f4be40bc",
        "_short_transfer_value": "662f836b02e44eedee9956ccc4e046da1cb414ebc921adb8800660905b01cccc",
        "subscription_to_form_values": "a3d9c718a69be699c412a7051e9bfdddfaa04b4c6d6f8adcb0c52a307d379450"
    }
}


def form(**overrides):
    return MultiDict({"form_page": "full", "monitor_mode": "precise",
                      "origin_select": "上海", "destination": "北京", "depart_date": "2026-12-10",
                      **overrides})


def projected(subscription):
    values = web.subscription_to_form_values(subscription)
    items = [(key, "true" if item is True else str(item)) for key, value in values.items()
             for item in (value if isinstance(value, (list, tuple)) else [value])
             if item is not False and item is not None]
    items.append(("ux2_concept_form", "true"))
    return MultiDict(items)


class FormContract(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "subscriptions.json"
        self.enterContext(patch.multiple(web, SUBSCRIPTIONS_PATH=self.path, FEEDBACK_PATH=root/"feedback.json",
                                         PAGE_PAYLOADS_DIR=root/"payloads"))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root/"absent.yaml"))
        self.enterContext(patch.dict(os.environ, {"NO_LIVE_API": "1", "MANAGEMENT_AUTH_REQUIRED": "0"}))
        self.enterContext(patch.dict(web.app.config, TESTING=True))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("network access")))
        self.enterContext(patch.object(web, "load_calendar", return_value={}))
        self.start = self.enterContext(patch.object(web, "start_background_collection", return_value=None))
        self.client = web.app.test_client()
        enable_csrf(self.client)

    def saved(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def rejected(self, values):
        before = self.path.read_bytes() if self.path.exists() else None
        with self.assertRaises(ValueError):
            web.build_subscription(values)
        self.assertEqual(self.client.post("/subscribe", data=values).status_code, 400)
        self.assertIs(self.client.post("/defaults_preview", data=values).get_json()["ok"], False)
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)
        self.start.assert_not_called()


class TestTrack1TransferTeamAndPassengerCounts(FormContract):
    def test_g01_short_transfer_total_12_parses_persists_projects_and_roundtrips(self):
        for value, limits in (("total_12", (None, 12)), ("extra_3", (3, None)), ("extra_6", (6, None)),
                              ("total_18", (None, 18)), ("total_24", (None, 24))):
            self.assertEqual(web.parse_short_transfer_limit(value), limits)
        self.assertEqual(self.client.post("/subscribe", data=form(short_transfer_limit="total_12")).status_code, 302)
        sub, = self.saved()
        for item in (sub, web.build_subscription(projected(sub))):
            hard = item["hard_constraints"]
            self.assertIsNone(hard["max_extra_duration_hours"])
            self.assertEqual(hard["max_total_duration_hours"], 12)
            self.assertEqual(item["advanced_rules"]["transfer"]["max_total_duration"], 12)
            self.assertIn("总时长不超12小时", str(web.build_success_summary(item)))
            self.assertEqual(projected(item)["short_transfer_limit"], "total_12")

    def test_g02_non_business_team_passenger_residual_never_inflates_passenger_or_seat_counts(self):
        for mode, scenario, expected in (("precise", "tourism", 1), ("quick", "business", 1),
                                         ("precise", "business", 20)):
            item = web.build_subscription(form(monitor_mode=mode, travel_scenario=scenario,
                                               adult_count="1", team_passenger_count="20"))
            for layer in (item, item["basic"], item["preferences"], item["soft_preferences"]):
                self.assertEqual(layer["passenger_count"], expected)
            for layer in (item["constraints"], item["hard_constraints"]):
                self.assertEqual(layer["economy_seats"], expected)
                self.assertEqual(layer["team_passenger_count"] or 0, 0 if expected==1 else 20)
            if expected == 1:
                self.assertEqual(item["soft_preferences"]["passengers"], dict(adult=1, child=0, elderly=0, infant=0))

    def test_g03_negative_non_integer_and_zero_passenger_or_seat_counts_fail_closed(self):
        self.assertEqual(web.parse_int("-1"), 0)
        self.assertEqual(web.parse_int("invalid", -1), 0)
        for invalid in (dict(adult_count="1", child_count="-1"), dict(passenger_count="-2"),
                        dict(team_passenger_count="-3"), dict(business_seats="-1"), dict(economy_seats="-1"),
                        dict(passenger_adult="abc"), dict(passenger_child="1.5"), dict(passenger_count=True),
                        dict(passenger_count="0"), dict(adult_count="0", child_count="0", elderly_count="0", infant_count="0")):
            self.rejected(form(**invalid))
        for field in ("adult_count", "passenger_count", "team_passenger_count", "business_seats", "economy_seats"):
            with self.assertRaises(ValueError):
                web.build_subscription(form(**{field: False}))
        self.assertEqual(web.build_subscription(form(adult_count=" ", passenger_adult="2"))["passenger_count"], 2)
        self.assertEqual(web.build_subscription(form(passenger_count=""))["passenger_count"], 1)


class TestTrack2TimeWindowsDatesAndOriginPrecedence(FormContract):
    def test_g04_custom_time_windows_reject_invalid_or_inverted_bounds_and_zero_pad_minutes(self):
        bad = [("25:00", "24:00"), ("06:00", "24:01"), ("08:99", "10:00"), ("24:00", "24:00"),
               ("24:00", "01:30"), ("noon", "18:00")]
        for start, end in bad:
            with self.assertRaises(ValueError):
                web.build_subscription(form(time_preference="custom", departure_time_start=start, departure_time_end=end))
            for pair in ("shared_departure_window", "shared_arrival_window", "departure_time", "arrival_time",
                         "outbound_departure_window", "outbound_arrival_window",
                         "return_departure_window", "return_arrival_window"):
                with self.assertRaises(ValueError):
                    web.build_subscription(form(ux2_concept_form="true", round_trip="true", return_date="2026-12-11",
                                                **{pair+"_start":start, pair+"_end":end}))
        for start, end, expected in (("7:05","9:30",["07:05","09:30"]), ("16:00","24:00",["16:00","24:00"]),
                                     ("09:00","09:00",["09:00","09:00"]),
                                     ("18:00","09:00",["18:00","09:00"]), ("22:30","1:30",["22:30","01:30"])):
            v = form(time_preference="custom", departure_time_start=start, departure_time_end=end)
            self.assertEqual(web.precise_window(v, "departure_time_start", "departure_time_end"), [expected])
            windows = web.build_subscription(v)["advanced_rules"]["time_windows"]
            self.assertEqual(windows["departure"], [expected])
            self.assertEqual([windows["hourly"]["departure_start"], windows["hourly"]["departure_end"]], expected)
            v.update(dict(ux2_concept_form="true", round_trip="true", return_date="2026-12-11",
                          shared_departure_window_start=start, shared_departure_window_end=end,
                          return_departure_window_start="11:15"))
            windows = web.build_subscription(v)["advanced_rules"]["time_windows"]
            self.assertEqual(windows["return_departure"], [expected])
        self.assertTrue(web.early_morning_allowed_from_windows("custom", [["7:00", "10:00"]]))
        self.assertTrue(web.early_morning_allowed_from_windows("custom", [["22:30", "08:30"]]))
        self.assertFalse(web.early_morning_allowed_from_windows("custom", [["22:30", "01:30"]]))
        quick = form(monitor_mode="quick", ux2_concept_form="true", time_preference="custom",
                     shared_departure_window_start="bad", shared_departure_window_end="99:99",
                     departure_time_start="25:00", departure_time_end="01:00")
        self.assertEqual(web.build_subscription(quick)["advanced_rules"]["time_windows"]["departure"], [["06:00","23:00"]])

    def test_g05_depart_and_return_dates_require_valid_iso_calendar_and_chronological_order(self):
        for field, bad in (("depart_date", ["", "2026-2-01", "2026/12/01","2026-02-29","2026-02-30","2026-13-01"]),
                           ("return_date", ["", "invalid", "2026-02-30","2026-12-09"])):
            for value in bad:
                self.rejected(form(round_trip="true", **{"return_date":"2026-12-10",field:value}))
        for fields in (dict(round_trip="true", return_date="2026-12-10"), dict(same_day_round_trip="true", return_date=""),
                       dict(travel_scenario="business", trip_natures="business_meeting", meeting_start="10:00", meeting_end="14:00")):
            sub = web.build_subscription(form(**fields))
            self.assertTrue(sub["round_trip"])
            self.assertEqual((sub["basic"]["return_date"], sub["return_date"]), ("2026-12-10","2026-12-10"))
        sub = web.build_subscription(form(depart_date=" 2026-10-01 "))
        self.assertEqual((sub["depart_date"],sub["basic"]["departure_date"],sub["return_date"]), ("2026-10-01","2026-10-01",None))

    def test_g06_origin_select_takes_precedence_over_stale_origin_manual_and_preserves_nonpreset_city_edits(self):
        v = form(origin_select="广州", origin_manual="北京")
        self.assertEqual(web.build_subscription(v)["origin"], "广州")
        self.assertIn("CAN",web.build_subscription(v)["origin_airports_active"])
        self.assertTrue(web.summarize_stations(v)["where"].startswith("广州"))
        self.assertTrue(self.client.post("/defaults_preview",data=v).get_json()["station_summaries"]["where"].startswith("广州"))
        with self.assertRaises(ValueError):
            web.build_subscription(form(origin_select="OTHER", origin_manual=""))
        with self.assertRaises(ValueError):
            web.build_subscription(form(form_page="quick", origin_select="OTHER", origin_manual="北京"))
        only = form(form_page="quick", origin_manual="北京")
        del only["origin_select"]
        self.assertEqual(web.build_subscription(only)["origin"], "北京")
        stored = web.subscription_to_form_values({"origin": "厦门", "origin_type": "city"})
        self.assertEqual((stored["origin_select"], stored["origin_manual"]), ("OTHER", "厦门"))
        for city in ("上海","北京","广州","深圳","成都","杭州","南京","东京","PVG"):
            sub = web.build_subscription(form(origin_select="OTHER",origin_manual=city))
            values = projected(sub)
            manual = city in {"东京", "PVG"}
            self.assertEqual((values["origin_select"],values["origin_manual"]), ("OTHER",city) if manual else (city,""))
            self.assertEqual(web.build_subscription(values)["origin"],sub["origin"])
        self.assertEqual(self.client.post("/subscribe", data=form(origin_select="OTHER", origin_manual="东京")).status_code, 302)
        sub, = self.saved()
        view = self.client.get("/settings?edit="+sub["subscription_id"])
        self.assertEqual(view.status_code, 200)
        self.assertIn('value="东京"', view.get_data(as_text=True))
        self.assertEqual(self.client.post("/subscribe", data=projected(dict(sub, _index=sub["subscription_id"]))).status_code, 302)
        self.assertEqual([s["origin"] for s in self.saved()], ["东京"])


class TestTrack3QuickUpdateAndWebEndToEnd(FormContract):
    def test_g07_quick_update_enforces_field_and_value_whitelist_with_zero_mutation_on_rejection(self):
        self.assertEqual(self.client.post("/subscribe",data=form()).status_code,302)
        sub, = self.saved()
        uid = sub["subscription_id"]
        url = f"/subscriptions/{uid}/quick-update"
        before = self.path.read_bytes()
        for field, value in (("time_preference","custom"), ("time_preference","bogus"), ("airline_policy","no_lcc"),
                             ("airline_policy","<bad>"), ("accept_self_transfer","yes"), ("accept_self_transfer",""),
                             ("refund_flexibility","free"), ("unknown","any")):
            with patch.object(web, "_subscription_repository", wraps=web._subscription_repository) as repository:
                self.assertFalse(web.update_subscription_preference(uid,field,value))
                repository.assert_not_called()
                self.assertEqual(self.client.post(url,data=dict(field=field,value=value)).status_code,400)
                repository.assert_not_called()
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.client.post(url,data=dict(field="time_preference",value="daytime")).status_code,302)
        updated, = self.saved()
        for layer in ("soft_preferences","hard_constraints"):
            self.assertEqual(updated[layer]["time_preference_mode"], "daytime")
            self.assertEqual(updated[layer]["time_preference"], "daytime")
        self.assertEqual(updated["hard_constraints"]["departure_time_policy"], "daytime")
        self.assertEqual(updated["hard_constraints"]["arrival_time_policy"], "daytime_only")
        for side in ("departure","arrival"):
            self.assertEqual(updated["soft_preferences"][side+"_time_windows"], [["06:00","20:00"]])
        self.assertEqual(self.client.post(url,data=dict(field="airline_policy",value="prefer_full_service")).status_code,302)
        updated["soft_preferences"]["airline_policy"] = "prefer_full_service"
        self.assertEqual(self.saved(),[updated])
        unknown = "/subscriptions/123e4567-e89b-12d3-a456-426614174999/quick-update"
        self.assertEqual(self.client.post(unknown,data=dict(field="accept_self_transfer",value="true")).status_code,404)

    def test_g08_subscribe_and_edit_routes_block_invalid_submissions_and_roundtrip_all_r63_contracts(self):
        for invalid in (dict(depart_date="2026-02-30"), dict(child_count="-1"),
                        dict(time_preference="custom", departure_time_start="24:00",departure_time_end="09:00")):
            self.assertEqual(self.client.post("/subscribe",data=form(**invalid)).status_code,400)
            self.assertFalse(self.path.exists())
            self.start.assert_not_called()
        v = form(origin_select="广州", origin_manual="北京", short_transfer_limit="total_12", team_passenger_count="20",
                 travel_scenario="tourism", ux2_concept_form="true", shared_departure_window_start="7:30",
                 shared_departure_window_end="11:15")
        response = self.client.post("/subscribe",data=v)
        self.assertEqual(response.status_code,302)
        original, = self.saved()
        uid = original["subscription_id"]
        self.assertEqual(str(UUID(uid)), uid)
        self.assertEqual(response.location,"/success?subscription_id="+uid)
        self.assertEqual(self.client.get("/settings?edit="+uid).status_code,200)
        values = projected(dict(original, _index=uid))
        self.assertEqual(self.client.post("/subscribe",data=values).status_code,302)
        edited, = self.saved()
        for sub in (original,edited):
            self.assertEqual((sub["subscription_id"],sub["origin"],sub["passenger_count"]),(uid,"广州",1))
            self.assertEqual(sub["hard_constraints"]["max_total_duration_hours"],12)
            self.assertFalse(sub["hard_constraints"]["team_passenger_count"])
            self.assertEqual(sub["advanced_rules"]["time_windows"]["departure"],[["07:30","11:15"]])
        self.assertEqual(self.start.call_count,2)


class TestTrack4Guards(unittest.TestCase):
    def test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact(self):
        def handoff_source(path):
            src = (ROOT / path).read_text(encoding="utf-8")
            # Replay historical source bytes before the R97 TTL and cache-label handoff.
            if path.startswith(tuple(f"tests/test_r{n}_" for n in (41, 51, 52, 53, 54, 55))):
                src = src.replace(
                    '40824, "8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e"',
                    '40824, "855215c759e4d93145ef0f82dd6d4895faeedc3bd50e3806920c5aa85c897f82"',
                    1,
                )
                src = src.replace(
                    '70588, "f1620e556c8103cb55f39f08f6c4cb3fb8663910d319f8ad81f0e17332c3841e"',
                    '65083, "01fcf0d1d10b125f16ed635b86e4fc2cdec4e6a92e53463b15878e68083bce82"',
                    1,
                )
            # Replay pre-R80 handoffs with the original verify_fare_rules digest.
            if path.startswith(tuple(f"tests/test_r{n}_" for n in range(50, 56))):
                src = src.replace(
                    "c0120524c3e675e88c602b3e18c62d3f8989c20faed0e4048d9c5a26b75a885d",
                    "87ddfdf2bfdfc728057901b36751a544287568ef6f54ba1d8a14638daf43e082",
                    1,
                )
            # Restore pre-R95 locks only for the historical R54/R55 handoff replay.
            if path.startswith(("tests/test_r54_", "tests/test_r55_")):
                src = src.replace(
                    '57721, "fe288a274ffab1200beff4bd886fa050ff5a90b5ec4b14ab79e52edb822e4195"',
                    '53260, "9be193cf38f23c2ee507d9e9a40a3b0d8a7f782cbcb807662b1f4423d8ece3a3"',
                    1,
                )
                src = src.replace(
                    "ff8a475dce21eca6e5756c8480797b6b20c1ff20b436c8152e5a55fae78df96e",
                    "6680473b730fee826f72c937d84d148e66de060ae2dd023865c9761ffdaaa4e3",
                    1,
                )
                src = src.replace(
                    '"4589760e094670f25738bb847e971584395b701a2ffa535e25feac4d34693d67"',
                    '"7a7f65209eb733f2edcc7438aaf6fd4afb63ffd5ef2f9df21b24881f0fdd0072"',
                    1,
                )
            if path.startswith(("tests/test_r41_", "tests/test_r54_", "tests/test_r55_")):
                src = src.replace(
                    '19543, "48e07f587f350e0961f49f60bb36ab45252c0ec9218f810055cfd83509edf0ba"',
                    '16030, "eeefaac3e4b1bdb9fce18e7d2db55adcd82e172ef59c7b4cd17aaa53dd571ad4"',
                    1,
                )
            if path.startswith("tests/test_r55_"):
                src = src.replace("99b6c2c75fe05845b4a2c9a9c4aa1d3f48ebceecd27baf4289f4a8a9716248bf", "f2d8c073a3271dadde15f04ec1687a6a8d8f0e6070e4eefc5811d9cfef1e55c3", 1)
            return src

        evolved_guards = {
            "tests/test_r56_greater_china_rates_and_domestic_airline_code_contracts.py": (14246, "66484308a5e623e4994ce6e978f5c50e1c7c8089941765dd722a5602e86a8ddc"),
            "tests/test_r59_cabin_anomaly_and_unbounded_budget_contracts.py": (11605, "ac7b5626a1145efd6d8ab797c2dda9bba3ab1d1c9afc76cf6e0c08d1a527a903"),
            "tests/test_r60_notifier_timestamp_daytime_and_zone_contracts.py": (16624, "5672dbff76d3d7d9498c086686a98c33d86bc798dd5f371c562151584123fcc7"),
            "tests/test_r61_price_estimator_missing_price_and_baggage_contracts.py": (18335, "3084888246a432950611aee05c3cf4adf4ca846184b97e0180727a81b4976b9e"),
            "tests/test_r62_comparable_percentile_domestic_baggage_and_redeye_contracts.py": (34152, "76af9c20a887277773d0025b31ce0054ffae6b51d2699fd656aa1e57b305b287"),
        }
        restored = {}
        modes = set()
        for path, (before, after, insertions) in HANDOFFS.items():
            if path in evolved_guards:
                continue
            src = handoff_source(path)
            lines = src.splitlines(True)
            if digest(src) == before:
                modes.add("baseline")
                for i, line in reversed(insertions):
                    self.assertEqual(lines.pop(i), line, path)
                self.assertEqual(digest("".join(lines)), after, path)
                restored[path] = src
            else:
                modes.add("candidate")
                self.assertEqual(digest(src), after, path)
                for i, line in insertions:
                    lines.insert(i, line)
                restored[path] = "".join(lines)
                self.assertEqual(digest(restored[path]), before, path)
        self.assertEqual(len(modes), 1)
        for path, (before, after, insertions) in (*r62.HANDOFFS.items(), *r61.HANDOFFS.items(), *r60.HANDOFFS.items()):
            if path in evolved_guards:
                continue
            src = restored[path] if path in restored else handoff_source(path)
            self.assertEqual(digest(src), after, path)
            lines = src.splitlines(True)
            for i, line in insertions:
                lines.insert(i, line)
            restored[path] = "".join(lines)
            self.assertEqual(digest(restored[path]), before, path)
        path = "tests/test_r58_atomic_replace_contention_contracts.py"
        old = restored[path].splitlines(keepends=True)
        old.insert(21, '    "analyzer.py": (562144, "96b79d504850ce177561cc21c3ebaf6261462b1cd35cf4c1edc40a7a1a674949"),\n')
        self.assertEqual(digest("".join(old)), (16806, "73f98cd8e961d542fc7957dd2ea1adf1fd50af44a654b0e62e421b1531d3b5ab"))
        for transfers in (r57.HANDOFFS, r55.HANDOFFS, r54.HANDOFFS):
            for path, (before, after, insertions) in transfers.items():
                if path in evolved_guards:
                    continue
                src = restored[path] if path in restored else handoff_source(path)
                self.assertEqual(digest(src), after, path)
                lines = src.splitlines(keepends=True)
                for index, line in insertions:
                    lines.insert(index, line)
                restored[path] = "".join(lines)
                self.assertEqual(digest(restored[path]), before, path)
        old_cache = '    "request_cache.py": (52429, "806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea"),\n'
        old_r51 = '    "tests/test_r51_cross_midnight_window_contracts.py": (18827, "c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82"),\n'
        for path, insertions, expected in (
                ("tests/test_r51_cross_midnight_window_contracts.py", [(38, old_cache)],
                 (18827, "c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82")),
                ("tests/test_r52_unverified_layover_comfort_contracts.py", [(26, old_r51), (38, old_cache)],
                 (19185, "caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f"))):
            lines = restored[path].splitlines(keepends=True)
            for index, line in insertions:
                lines.insert(index, line)
            self.assertEqual(digest("".join(lines)), expected, path)
        r62.TestTrack4Guards(self._testMethodName).debug()
        r61.TestTrack4Guards(self._testMethodName).debug()
        r60.TestTrack4Guards(self._testMethodName).debug()
        files = {**{k: v for k, v in r55.PROTECTED_FILES.items()
                    if k not in {"tests/test_r50_history_window_and_juhe_timestamp_contracts.py",
                                 "web_form.py", "form_structure.py", "tests/test_r40_same_day_combo_contracts.py",
                                 "tests/test_r41_legitimate_empty_response_contracts.py"}},
                 "main.py": (201186, "dbf4eedff534dedc1ac4d0656c50063c466edd64b46db259b6f135c8678099e1"),
                 "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
                 "notifier.py": (682808, "f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717")}
        files.update(r58.EXTRA)
        files.update(evolved_guards)
        files["atomic_json_store.py"] = (11481, "1b32ed999889d22ccfaae6e10a3b150bec628b8087c9860ec5f736a87c56ce71")
        files["price_estimator.py"] = (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f")
        files["project_time.py"] = (474, "075b6a553e6208c657c2281b8ba36ee8b22402c4489f11e6c70253413bca25d5")
        files["analyzer.py"] = (585242, "b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae")
        files["companion_constraints.py"] = (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b")
        self.assertEqual(len(files), 32)
        for path, expected in files.items():
            self.assertEqual(digest((ROOT/path).read_text(encoding="utf-8")), expected, path)
        if "candidate" in modes:
            scopes = {**r55.SCOPES, **r56.EXTRA_SCOPES, ("mixed_cabin.py", None): r57.SOURCE_LOCKS}
            self.assertEqual(sum(map(len, scopes.values())), 67)
        locks_to_check = dict(r62.SCOPE_HASHES)
        if "candidate" in modes:
            locks_to_check.update(SCOPE_HASHES)
        for path, locks in locks_to_check.items():
            src = (ROOT/path).read_text(encoding="utf-8")
            nodes = {n.name:n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
            for name, expected in locks.items():
                self.assertEqual(digest(ast.get_source_segment(src, nodes[name]))[1], expected, name)
        for path in SCOPE_HASHES:
            src = (ROOT/path).read_text(encoding="utf-8")
            self.assertEqual(len(src) - len(src.rstrip("\n")), 1, path)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        r62.TestTrack4Guards(self._testMethodName).debug()


if __name__ == "__main__":
    unittest.main()
