"""Offline contracts for date-bound mixed-cabin quotes, safe fares and guard handover."""
import ast
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import inspect
from pathlib import Path
import re
import unittest

import analyzer
import mixed_cabin as mixed
import notifier
from mixed_cabin_reference import build_mixed_cabin_reference_price
from test_mixed_cabin_phase1 import MIXED_ALLOCATION, MIXED_PASSENGERS
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r44_roundtrip_full_pool_selection_contracts as r44

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = dict(passengers=MIXED_PASSENGERS, route_type="international", cabin_allocation=MIXED_ALLOCATION)
BAD = (None, "", True, "bad", 0, -1, float("nan"), float("inf"), float("-inf"),
       Decimal("Infinity"), "inf", "1e400", 10**400)
OUT, RET = "2026-10-01", "2026-10-06"
SOURCE_LOCKS = {
    "_flight_key": "a87e90f62d57a7592dc6034410ff1a7d90cbbd27c68b11eaabbdc838da4f044f",
    "strict_leg_identity": "b80dca0e4f9a8a062f7bde67abc5eaec6f17a6293e964b330a3583935b581b15",
    "match_mixed_cabin_roundtrip_strict": "baec5d0fc055813562bead940fe6024ee8250cdec26f427a680a0f3951fde386",
    "_mixed_price_tiers": "a8a0c7b98f2461acd62dd6afbcc5fed18041c46287302270db035a6a570e922d",
}
HANDOFFS = {
    "tests/test_r53_http_retry_classification_contracts.py": (
        (19170, "d29644b0d042bedc7ffe69135c0ca0a1f1cd4e05106434db93033112b79f8b55"),
        (19073, "cd594514bccd76835ff7a5c02a99f6d2bbcf68e72204c1189b88ab345b38002c"),
        [
            (34, "    \"analyzer.py\": (562067, \"9f27b97eeb60cd477b825b8a0bc36cc7ef0f3292a52d7652665ae49c929bd6d7\"),\n"),
        ],
    ),
    "tests/test_r54_searchapi_source_contracts.py": (
        (28641, "df8f5e241eeaa9d90e16bf8985235e83be971c1be44304175b330a4ef4a7d95a"),
        (28544, "2d7b4a21e69724e0dce9e24cd124bc57fddd6b396329c4bd93f1f7657bac6ffd"),
        [
            (31, "    \"analyzer.py\": (562067, \"9f27b97eeb60cd477b825b8a0bc36cc7ef0f3292a52d7652665ae49c929bd6d7\"),\n"),
        ],
    ),
    "tests/test_r55_cli_exit_and_telemetry_isolation_contracts.py": (
        (28924, "1a099f8fa8c45ca28559a78452f31ced829707a515f9080d6fadee18f3f1597a"),
        (26789, "7a7aba011490eec262f9d46f1e7600e0c393d75aa444a00d42810bcbb09a7d7b"),
        [
            (16, "    \"analyzer.py\": (562067, \"9f27b97eeb60cd477b825b8a0bc36cc7ef0f3292a52d7652665ae49c929bd6d7\"),\n"),
            (390, "        self.assertEqual(len(PROTECTED_FILES), 25)\n"),
            (414, "\n"),
            (415, "        rebuilt = {}\n"),
            (416, "        for path, (before, after, insertions) in HANDOFFS.items():\n"),
            (417, "            text = (ROOT/path).read_text(encoding=\"utf-8\")\n"),
            (418, "            self.assertEqual(digest(text), after, path)\n"),
            (419, "            lines = text.splitlines(keepends=True)\n"),
            (420, "            for idx, line in insertions:\n"),
            (421, "                lines.insert(idx, line)\n"),
            (422, "            rebuilt[path] = \"\".join(lines)\n"),
            (423, "            self.assertEqual(digest(rebuilt[path]), before, path)\n"),
            (424, "\n"),
            (425, "        restored = {}\n"),
            (426, "        for path, (before, after, insertions) in r54.HANDOFFS.items():\n"),
            (427, "            text = rebuilt[path] if path in rebuilt else (ROOT/path).read_text(encoding=\"utf-8\")\n"),
            (428, "            b = text.encode(\"utf-8\")\n"),
            (429, "            self.assertEqual((len(b), sha256(b).hexdigest()), after, path)\n"),
            (430, "            lines = text.splitlines(keepends=True)\n"),
            (431, "            for idx, line in insertions:\n"),
            (432, "                lines.insert(idx, line)\n"),
            (433, "            b = \"\".join(lines).encode(\"utf-8\")\n"),
            (434, "            self.assertEqual((len(b), sha256(b).hexdigest()), before, path)\n"),
            (435, "            restored[path] = lines\n"),
            (436, "        old_cache = '    \"request_cache.py\": (52429, \"806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea\"),\\n'\n"),
            (437, "        old_r51 = '    \"tests/test_r51_cross_midnight_window_contracts.py\": (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\"),\\n'\n"),
            (438, "        for path, insertions, expected in (\n"),
            (439, "            (\"tests/test_r51_cross_midnight_window_contracts.py\", [(38, old_cache)],\n"),
            (440, "             (18827, \"c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82\")),\n"),
            (441, "            (\"tests/test_r52_unverified_layover_comfort_contracts.py\", [(26, old_r51), (38, old_cache)],\n"),
            (442, "             (19185, \"caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f\")),\n"),
            (443, "        ):\n"),
            (444, "            lines = restored[path]\n"),
            (445, "            for idx, line in insertions:\n"),
            (446, "                lines.insert(idx, line)\n"),
            (447, "            b = \"\".join(lines).encode(\"utf-8\")\n"),
            (448, "            self.assertEqual((len(b), sha256(b).hexdigest()), expected, path)\n"),
        ],
    ),
    "tests/test_r56_greater_china_rates_and_domestic_airline_code_contracts.py": (
        (15284, "8889d8b863bf7640b72b28f32f9a3c028e1e9da587d9c6bcc6d003823a83d3cb"),
        (14717, "01d8470d2548250b4f74a781ce6b70e003e96de370adc4d4c4448f4a35568827"),
        [
            (185, "        files = {**r55.PROTECTED_FILES,\n"),
            (186, "                 \"main.py\": (178961, \"ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3\"),\n"),
            (187, "                 \"tests/test_r55_cli_exit_and_telemetry_isolation_contracts.py\":\n"),
            (188, "                     (28924, \"1a099f8fa8c45ca28559a78452f31ced829707a515f9080d6fadee18f3f1597a\")}\n"),
            (189, "        self.assertEqual(len(files), 27)\n"),
            (190, "        for path, expected in files.items():\n"),
            (191, "            raw = (ROOT/path).read_text(encoding=\"utf-8\").encode(\"utf-8\")\n"),
            (192, "            self.assertEqual((len(raw), sha256(raw).hexdigest()), expected, path)\n"),
        ],
    ),
}


def leg(no, price, **details):
    return dict(flight_combo=no, price=price, **details)


def combo(ob=None, rt=None, **fields):
    return {"outbound": leg("MU225", 3000, departure_date=OUT) if ob is None else ob,
            "return": leg("JL891", 3200, departure_date=RET) if rt is None else rt, **fields}


def match(combos, ob=None, rt=None):
    return mixed.match_mixed_cabin_combinations(
        combos, [leg("MU225", 5683, departure_date=OUT)] if ob is None else ob,
        [leg("JL891", 6000, departure_date=RET)] if rt is None else rt, **OPTIONS)


def ref(matching):
    return build_mixed_cabin_reference_price(primary_plan=None, mixed_matching=matching,
                                             cabin_summary={"economy_unit_price": 2200}, **OPTIONS)


def safe(case, func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except AssertionError:
        raise
    except Exception as exc:
        case.fail(f"unexpected exception: {type(exc).__name__}: {exc}")


def dated_leg(no, price, day, inbound=False, **kw):
    row = r44.leg(no, price, inbound, **kw)
    row.update(departure_date=day, departure_time=day+" 08:15", arrival_time=day+" 10:25")
    row["segments"][0].update(dep_time=row["departure_time"], arr_time=row["arrival_time"])
    return row


def pair(out_economy, business=None):
    out = r44.analysis(out_economy, r44.MIXED, business if business is not None else [
        dated_leg("MU225", 5683, OUT, cabin_class="business")])
    ret = r44.analysis([dated_leg("JL891", 3200, RET, True)], r44.MIXED,
                       [dated_leg("JL891", 6000, RET, True, cabin_class="business")])
    return out, ret


def payload(out, ret, rt):
    prefs = dict(r44.MIXED)
    subscription = dict(hard_constraints=prefs, preferences=prefs, soft_preferences=prefs,
                        budget_scope="all", cabin_allocation=MIXED_ALLOCATION, route_type="international",
                        basic={"passenger_count": 5, "route_type": "international"})
    bundle = dict(out, round_trip_analysis=rt, return_analysis=ret,
                  cabin_policy_summary={"economy_unit_price": min(f["price"] for f in out["all_flights"])})
    route = dict(origin="PVG", destination="KIX", depart_date=OUT, return_date=RET,
                 route_type="international", round_trip=True)
    return notifier.build_notification_payload(bundle, route_info=route, subscription=subscription)


class TestTrack1DepartureDateConsistentMatching(baggage.ContractBase):
    def test_g01_cross_date_business_quotes_never_pair_with_adjacent_or_flexible_date_economy_legs(self):
        for side, day, fields in (
            ("outbound", "2026-09-30", {"departure_date": "2026-09-30"}),
            ("outbound", "2026-10-02", {"depart_date": "2026-10-02"}),
            ("return", "2026-10-07", {"segments": [{"dep_time": "2026-10-07T19:00"}]}),
            ("return", "2026-10-07", {"departure_time": "2026-10-07 19:00"})):
            c = combo()
            f = c[side]
            del f["departure_date"]
            f.update(fields)
            got = match([c])
            self.assertEqual(got["priceable"], [], side)
            self.assertIn(f"{f['flight_combo']}({day})", got["unpriceable"][0]["mixed_cabin_reason"])

    def test_g02_multi_date_business_pool_isolates_per_date_minima_and_fails_closed_on_one_sided_dates(self):
        pool = [leg("MU225", price, date=day) for day, price in
                ((OUT, 6000), ("2026-10-02", 4100), (OUT, 5683))]
        for day, price in ((OUT, 5683), ("2026-10-02", 4100)):
            got = match([combo(leg("MU225", 3000, dep_date=day))], pool)
            self.assertEqual(got["priceable"][0]["business_outbound"]["price"], price)
            self.assertEqual(got["business_visible_count"], 3)
        for a,b in ((OUT, ""), ("", OUT), ("2026-02-30", OUT), (OUT, "2026-02-30")):
            self.assertEqual(match([combo(leg("MU225", 3000, date=a))], [leg("MU225",5683,date=b)])["priceable"], [])
        self.assertEqual(len(match([combo(leg("MU225",3000))], [leg("MU225",5683)])["priceable"]), 1)
        helper = getattr(mixed, "_leg_depart_date", None)
        self.assertTrue(callable(helper))
        f = dict(date=OUT, segments=[dict(dep_date=RET, dep_time="2026-10-07T23:25")], dep_time="2026-10-08 10:00")
        for day in (OUT, RET, "2026-10-07", "2026-10-08"):
            self.assertEqual(helper(f), day)
            if day == OUT:
                f.pop("date")
            elif day == RET:
                f["segments"][0].pop("dep_date")
            else:
                f.pop("segments", None)

    def test_g03_analyze_round_trip_mixed_cabin_excludes_cross_date_economy_candidates_and_prices_same_date(self):
        old = r44.select(*r44.mixed_inputs(29))
        self.assertEqual(r44.numbers(old["top_combinations"][0]), ("MU225", "JL891"))
        self.assertEqual(old["top_combinations"][0]["passenger_total_price"], 40416)
        cheap = [dated_leg("MU225", 500+i, "2026-11-30") for i in range(25)]
        valid = dated_leg("MU225", 3000, "2026-12-01")
        out = r44.analysis([*cheap, valid], r44.MIXED, [dict(valid, price=5683, cabin_class="business")])
        _, ret = r44.mixed_inputs(0)
        result = r44.select(out, ret)
        self.assertEqual([(p["outbound"]["departure_date"], p["passenger_total_price"])
                          for p in result["top_combinations"]], [("2026-12-01", 40416)])
        matching = result["mixed_cabin_matching"]
        self.assertEqual(matching["stats"], {"candidates": 24, "full": 1, "partial": 23})


class TestTrack2StrictAndCombinationPriceSafety(unittest.TestCase):
    def test_g04_strict_oneway_and_roundtrip_ignore_missing_and_nonfinite_prices_without_crashing(self):
        def inputs(inbound):
            no, day = ("JL891", RET) if inbound else ("MU225", OUT)
            good = dated_leg(no, 3200 if inbound else 3000, day, inbound)
            premium = dict(good, price=6000 if inbound else 5683, cabin_class="business")
            missing = dict(good)
            del missing["price"]
            return [missing, *[dict(good, price=v) for v in BAD], None, good, premium]
        opts = dict(allocation=MIXED_ALLOCATION, passengers=MIXED_PASSENGERS, route_type="international")
        out, ret = inputs(False), inputs(True)
        options = safe(self, mixed.match_mixed_cabin_oneway_strict, out, OUT, **opts)
        self.assertEqual([o["amount"] for o in options], [19616])
        pairs = safe(self, mixed.match_mixed_cabin_roundtrip_strict, out, ret, OUT, RET, **opts)
        self.assertEqual([o["amount"]+r["amount"] for o,r in pairs], [40416])

    def test_g05_business_price_map_and_reference_reject_nonfinite_overflow_bool_and_nonpositive_quotes(self):
        for value in BAD:
            row = leg("MU225", value, departure_date=OUT)
            self.assertEqual(safe(self, mixed._business_price_map, [row]), {}, repr(value))
            self.assertIsNone(safe(self, mixed._business_reference, [row], []), repr(value))
        rows = [leg("MU225", p) for p in BAD]
        self.assertEqual(ref({"business_reference": safe(self, mixed._business_reference, rows, [])})["kind"], "unavailable")
        self.assertEqual(safe(self, mixed._business_price_map, [None, {"price": 19}]), {})

    def test_g06_match_mixed_cabin_combinations_routes_invalid_economy_prices_to_unpriceable_without_crashing(self):
        for side in ("outbound","return"):
            for value in BAD:
                for override in (True,False):
                    c = combo()
                    if override and value is not None:
                        c[side+"_price"] = value
                    else:
                        c[side+"_price"] = None
                        c[side]["price"] = value
                    got = safe(self, match, [c, combo()])
                    self.assertEqual([f["passenger_total_price"] for f in got["priceable"]], [40416])
                    self.assertEqual(len(got["unpriceable"]), 1)
                    self.assertIn("经济舱有效报价缺失", got["unpriceable"][0]["mixed_cabin_reason"])
        self.assertEqual(match([combo(outbound_price=None)])["priceable"][0]["passenger_total_price"], 40416)


class TestTrack3NotifierAndReferenceChainIntegration(baggage.ContractBase):
    def test_g07_cross_date_unmatched_round_never_leaks_economy_combo_into_notifier_and_preserves_synthetic_reference(self):
        out, ret = pair([dated_leg("MU225", 2200, "2026-09-30")])
        rt = r44.select(out, ret)
        self.assertEqual(payload(out, ret, rt)["recommended_plans"], [])
        result = ref(rt["mixed_cabin_matching"])
        self.assertEqual(result["kind"], "synthetic_oneway")
        self.assertIn("不同航班,非可订组合", result["label"])
        self.assertEqual(result["source_prices"], {"economy":2200, "business":5683})

    def test_g08_mixed_cabin_three_carriers_survive_injected_nonfinite_quotes_with_exact_same_date_pricing(self):
        rows = [dated_leg("MU225", v, OUT, cabin_class="business") for v in (float("inf"),float("nan"),None,5683)]
        rows.append(dated_leg("MU225", 4100, "2026-10-02", cabin_class="business"))
        out, ret = pair([dated_leg("MU225", 3000, OUT), dated_leg("MU225", 2200, "2026-09-30")], rows)
        rt = safe(self, r44.select, out, ret)
        p = safe(self, payload, out, ret, rt)
        self.assertEqual([plan["price"] for plan in p["recommended_plans"]], [40416])
        for render in (notifier.render_email, notifier.render_pushplus, notifier.render_detail_html):
            output = safe(self, render, deepcopy(p))
            body = (output[1] if isinstance(output, tuple) else output).replace(",", "")
            self.assertIn("40416", body, render.__name__)
            self.assertNotRegex(body, r"(?i)(?<![a-z])(?:inf(?:inity)?|nan)(?![a-z])")
            self.assertNotIn("37250", body)
            self.assertNotIn("38216", body)


def digest(text):
    b = text.encode("utf-8")
    return len(b), sha256(b).hexdigest()


class TestTrack4Guards(unittest.TestCase):
    def test_g09_protected_files_scoped_ast_locks_and_module_constants_are_exact(self):
        from tests import test_r54_searchapi_source_contracts as r54
        from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
        from tests import test_r56_greater_china_rates_and_domestic_airline_code_contracts as r56

        files = {**r55.PROTECTED_FILES,
                 "main.py": (178961, "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3"),
                 "domestic_fare_rules.py": (8262, "e08504195c70fc3806fe29f6d9aae2505673aaa67e8f446fc9e037a8bbe2539e"),
                 "price_estimator.py": (22967, "0434bc4e63e594533965edbca3e98bf836b4e7bacdeb429ae7091875bfa4f858")}
        self.assertEqual(len(files), 27)
        for path, expected in files.items():
            self.assertEqual(digest((ROOT/path).read_text(encoding="utf-8")), expected, path)
        scopes = {**r55.SCOPES, **r56.EXTRA_SCOPES, ("mixed_cabin.py",None): SOURCE_LOCKS}
        self.assertEqual(sum(map(len,scopes.values())), 73)
        for (path,cls), locks in scopes.items():
            src = (ROOT/path).read_text(encoding="utf-8")
            nodes = ast.parse(src).body
            if cls:
                nodes = next(n for n in nodes if isinstance(n,ast.ClassDef) and n.name==cls).body
            for name,h in locks.items():
                node, = [n for n in nodes if isinstance(n,ast.FunctionDef) and n.name==name]
                self.assertEqual(sha256(ast.get_source_segment(src,node).encode("utf-8")).hexdigest(), h, name)
        self.assertEqual(len(r55.INSPECT), 2)
        for n,h in r55.INSPECT.items():
            self.assertEqual(sha256(inspect.getsource(getattr(analyzer,n)).encode("utf-8")).hexdigest(), h)
        for path,tail in (("analyzer.py",7),("mixed_cabin.py",1)):
            src = (ROOT/path).read_text(encoding="utf-8")
            self.assertEqual(len(src)-len(src.rstrip("\n")),tail)
        self.assertEqual(mixed.MIXED_CABIN_DISCLOSURE, "混舱为两舱分别报价合成,同航班两舱库存需分别验证,能否同机混订以支付页/客服为准")

        restored = {}
        for transfers in (HANDOFFS, r55.HANDOFFS, r54.HANDOFFS):
            for path,(before,after,insertions) in transfers.items():
                src = restored[path] if path in restored else (ROOT/path).read_text(encoding="utf-8")
                self.assertEqual(digest(src),after,path)
                lines = src.splitlines(keepends=True)
                for index,line in insertions:
                    lines.insert(index,line)
                restored[path] = "".join(lines)
                self.assertEqual(digest(restored[path]),before,path)
            restored[path] = lines
        old_cache = '    "request_cache.py": (52429, "806b2d9328b6ddddfb80c1e08a12e3779ca90c2450c1f4afda897c903075daea"),\n'
        old_r51 = '    "tests/test_r51_cross_midnight_window_contracts.py": (18827, "c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82"),\n'
        for path, insertions, expected in (
            ("tests/test_r51_cross_midnight_window_contracts.py", [(38, old_cache)],
             (18827, "c65a408f9df56c3763eddd116bb5e2e50aadc5ee4fd589185812209381859e82")),
            ("tests/test_r52_unverified_layover_comfort_contracts.py", [(26, old_r51), (38, old_cache)],
             (19185, "caab9761dff9d7d5565f8c8f382f2072bbc2be9b28053b9c531788a10cf02f8f")),
        ):
            lines = restored[path].splitlines(keepends=True)
            for idx, line in insertions:
                lines.insert(idx, line)
            b = "".join(lines).encode("utf-8")
            self.assertEqual((len(b), sha256(b).hexdigest()), expected, path)

    def test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        from tests import test_r56_greater_china_rates_and_domestic_airline_code_contracts as r56

        result = r56.TestTrack4Guards("test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").run()
        self.assertEqual(result.testsRun, 1)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)


if __name__ == "__main__":
    unittest.main()
