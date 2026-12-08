"""Offline contracts for ledger migration and unverified source-cache evidence."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import analyzer
import api_usage
import basket_collect
import collection_ledger as ledger
import collection_plan
import config_loader
import observation_time
import observations_store as obs
import request_cache
import research_cohort
import storage
import tcurve
import test_sqlite_connection_lifecycle as lifecycle
from sources import juhe_source
from sources.aggregator import FlightAggregator
from test_research_cohort_v2 import _ready_backup_evidence
from tests import test_r63_form_validation_and_quick_update_contracts as r63

OLD_COLLECTION_CELLS_SCHEMA = """
CREATE TABLE IF NOT EXISTS collection_cells (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  round_id TEXT NOT NULL,
  request_fingerprint TEXT NOT NULL,
  planned_at_utc TEXT NOT NULL,
  started_at_utc TEXT,
  finished_at_utc TEXT,
  observed_day_shanghai TEXT,
  cohort_id TEXT,
  sample_role TEXT NOT NULL DEFAULT 'legacy'
    CHECK(sample_role IN ('trajectory_anchor','cross_sectional_probe','user_monitor','legacy')),
  route_type TEXT NOT NULL,
  origin_airport TEXT NOT NULL,
  dest_airport TEXT NOT NULL,
  depart_date TEXT NOT NULL,
  cabin_class TEXT NOT NULL,
  source TEXT NOT NULL,
  execution_status TEXT NOT NULL
    CHECK(execution_status IN ('planned','running','success','empty','failed','skipped','reused','interrupted')),
  reuse_kind TEXT
    CHECK(reuse_kind IS NULL OR reuse_kind IN ('in_round_cache','persistent_cache','panel')),
  skip_reason_code TEXT,
  error_type TEXT,
  error_code TEXT,
  raw_result_count INTEGER,
  valid_result_count INTEGER,
  written_count INTEGER,
  cache_status TEXT,
  quota_status TEXT,
  method_version TEXT NOT NULL,
  UNIQUE(round_id, request_fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_collection_cells_daily
ON collection_cells (
  origin_airport, dest_airport, depart_date,
  observed_day_shanghai, cabin_class, source
);
"""
PROTECTED = {
    "collection_plan.py": (40824, "855215c759e4d93145ef0f82dd6d4895faeedc3bd50e3806920c5aa85c897f82"),
    "request_cache.py": (53260, "9be193cf38f23c2ee507d9e9a40a3b0d8a7f782cbcb807662b1f4423d8ece3a3"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "research_cohort.py": (26878, "0becbaf2d12d9775d379240fc5f7782dd6356b01e165a45349da4a8190ecd801"),
    "basket_collect.py": (39889, "ea960f9af597e70450920796fe398f238d161eb0c28071c136f853f158572f06"),
    "web_form.py": (129348, "fe4d5b1ba3090812cd3b4037f653a3eedcb265c9f73d9559788964355570f689"),
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "tests/test_r63_form_validation_and_quick_update_contracts.py": (37106, "1eb3d717c3346c24a47f60ea3901a1884242aa321671ff052bb1bfdfcbc863cc"),
}
DAY = date(2026, 8, 26)
SH = timezone(timedelta(hours=8))
T0 = datetime(2026, 8, 26, 8, 50, tzinfo=SH)
T1 = T0 + timedelta(minutes=12)
ORIG, DEST, DEPART = "PVG", "KIX", "2026-09-02"
KIND = "internal_source_cache"
HIST = "SELECT * FROM collection_cells WHERE id <= 10 ORDER BY id"


class SourceClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return T1.astimezone(tz or SH)


class LocalClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return T1.astimezone(tz) if tz else T1.astimezone().replace(tzinfo=None)


def raw_offer(day):
    return {"error_code": 0, "result": {"flightInfo": [{
        "flightNo": "MU225", "airline": "MU", "departure": ORIG, "arrival": DEST,
        "departureDate": day, "arrivalDate": day, "departureTime": "10:30",
        "arrivalTime": "14:30", "ticketPrice": 1100, "duration": "03h00m",
    }]}}


def seed(path):
    obs.init_observations_db(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(OLD_COLLECTION_CELLS_SCHEMA)
        for i, status, kind in [(1, "reused", "in_round_cache"), (2, "reused", "persistent_cache"),
                                (3, "reused", "panel"), (4, "success", None), (5, "empty", None),
                                (6, "failed", None), (8, "skipped", None), (10, "interrupted", None)]:
            db.execute("""INSERT INTO collection_cells
                (id,round_id,request_fingerprint,planned_at_utc,route_type,origin_airport,dest_airport,
                 depart_date,cabin_class,source,execution_status,reuse_kind,method_version)
                VALUES (?, 'history', ?, '2026-07-01T00:00:00Z', 'international','PVG','KIX',
                        '2026-07-31','economy','juhe',?,?, 'legacy-v1')""", (i, str(i), status, kind))
        db.execute("UPDATE sqlite_sequence SET seq=90 WHERE name='collection_cells'")
        return db.execute(HIST).fetchall()


class Isolated:
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "observations.sqlite3"
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", self.root/"missing.yaml"))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("network blocked")))
        self.enterContext(patch.object(ledger, "append_round_evidence"))
        self.source = juhe_source.JuheSource()
        self.source.route_type = "international"

    def rows(self, sql, params=()):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql, params).fetchall()

    def request(self, plan):
        return plan.add_request(self.source, ORIG, DEST, DEPART, {"adult": 1}, force_fresh=True,
                                route_type="international", sample_role="cross_sectional_probe")

    def record(self, rid, kind=KIND):
        req = self.request(collection_plan.CollectionPlan())
        session = ledger.CollectionLedgerSession(round_id=rid, db_path=self.db)
        session.plan([req])
        session.start(req)
        session.finish(req, {"source_status": "cache" if kind else "success", "flights": [{"price": 1100}]},
                       cache_status="cache" if kind else "fresh", reuse_kind=kind)
        session.finalize()
        self.assertFalse(session.degraded)
        return self.rows("SELECT execution_status,reuse_kind FROM collection_cells WHERE round_id=?", (rid,))

    def offline_source(self):
        request_cache.reset_for_tests(self.root/"outer")
        self.addCleanup(request_cache.reset_for_tests, None)
        self.enterContext(patch.dict(os.environ, {"JUHE_FLIGHT_KEY": "offline-fixture"}))
        self.enterContext(patch.object(juhe_source, "_cache_dir", return_value=self.root/"source"))
        self.enterContext(patch.object(juhe_source, "shanghai_today", return_value=DAY))
        self.enterContext(patch.object(juhe_source, "datetime", SourceClock))
        for mod in (request_cache, ledger, observation_time, obs):
            self.enterContext(patch.object(mod, "datetime", LocalClock))
        self.assertTrue(self.source._write_cache(ORIG, DEST, DEPART, "economy", raw_offer(DEPART),
                                                 fetched_at=T0.isoformat()))


class TestTrack1SchemaAndIdempotentMigration(Isolated, unittest.TestCase):
    def test_g01_fresh_and_legacy_seeded_databases_accept_internal_source_cache_and_reject_unknown_reuse_kind(self):
        self.assertEqual(ledger.REUSE_KINDS, {"in_round_cache", "persistent_cache", "panel", KIND})
        for legacy in (False, True):
            self.db = self.root / f"ledger-{legacy}.db"
            if legacy:
                before = seed(self.db)
                with self.assertRaises(sqlite3.IntegrityError):
                    self.rows("UPDATE collection_cells SET reuse_kind=? WHERE id=1", (KIND,))
            ledger.init_collection_ledger(self.db)
            self.assertEqual(self.record("current"), [("reused", KIND)])
            with self.assertRaises(sqlite3.IntegrityError):
                self.rows("UPDATE collection_cells SET reuse_kind='unknown_cache_kind' WHERE round_id='current'")
            if legacy:
                self.assertEqual(self.rows(HIST), before)
                self.assertGreater(self.rows("SELECT id FROM collection_cells WHERE round_id='current'")[0][0], 90)

    def test_g02_migration_is_zero_write_idempotent_and_preserves_constraints_indexes_and_foreign_keys(self):
        before = seed(self.db)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE INDEX extra_round ON collection_cells(round_id)")
            db.execute("CREATE TABLE child(parent_id REFERENCES collection_cells(id) ON DELETE CASCADE)")
            db.execute("INSERT INTO child VALUES (1)")
            db.execute("CREATE TABLE audit(value)")
            db.execute("CREATE TRIGGER extra_trigger AFTER UPDATE ON collection_cells BEGIN INSERT INTO audit VALUES(new.id); END")
        @contextmanager
        def with_fk(path):
            with closing(sqlite3.connect(path)) as c:
                c.execute("PRAGMA foreign_keys=ON")
                yield c
                self.assertEqual(c.execute("PRAGMA foreign_keys").fetchone(), (1,))
        with patch.object(ledger, "managed_observation_connection", with_fk):
            ledger.init_collection_ledger(self.db)
        ddl = self.rows("SELECT sql FROM sqlite_schema WHERE name='collection_cells'")[0][0]
        self.assertIn(KIND, ddl)
        self.assertIn("AUTOINCREMENT", ddl)
        self.assertEqual(self.rows("PRAGMA table_info(collection_cells)")[0][5], 1)
        self.assertEqual(self.rows(HIST), before)
        self.assertEqual(self.rows("SELECT * FROM child"), [(1,)])
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual([r[2] for r in db.execute("PRAGMA index_info(idx_collection_cells_daily)")],
                             ["origin_airport","dest_airport","depart_date","observed_day_shanghai","cabin_class","source"])
            self.assertEqual([r[2] for r in db.execute("PRAGMA index_info(extra_round)")], ["round_id"])
            db.execute("UPDATE collection_cells SET reuse_kind=reuse_kind WHERE id=1")
            self.assertEqual(db.execute("SELECT * FROM audit").fetchall(), [(1,)])
            for assignment in ("request_fingerprint='2'", "sample_role='bad'", "execution_status='bad'", "reuse_kind='bad'"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE collection_cells SET "+assignment+" WHERE id=1")
        for path in (self.db, self.root/"fresh.db"):
            ledger.init_collection_ledger(path)
            with closing(sqlite3.connect(path)) as observer:
                def versions():
                    return tuple(observer.execute("PRAGMA "+p).fetchone() for p in ("schema_version","data_version"))
                version = versions()
                rows = observer.execute("SELECT * FROM collection_cells ORDER BY id").fetchall()
                for _ in range(3):
                    ledger.init_collection_ledger(path)
                    with closing(sqlite3.connect(path)) as c:
                        statements = []
                        c.set_trace_callback(statements.append)
                        self.assertFalse(ledger._ensure_collection_cells_schema(c))
                        self.assertEqual(c.total_changes, 0)
                        self.assertTrue(all(s.lstrip().upper().startswith(("SELECT","PRAGMA")) for s in statements))
                    self.assertEqual(versions(), version)
                    self.assertEqual(observer.execute("SELECT * FROM collection_cells ORDER BY id").fetchall(), rows)
        with closing(sqlite3.connect(self.db)) as c:
            c.execute("DROP INDEX idx_collection_cells_daily")
            self.assertTrue(ledger._ensure_collection_cells_schema(c))
            self.assertEqual(c.execute(HIST).fetchall(), before)
            self.assertFalse(ledger._ensure_collection_cells_schema(c))


class TestTrack2AtomicRollbackAndEndToEndBasketFlow(Isolated, unittest.TestCase):
    def test_g03_mid_migration_fault_injection_rolls_back_atomically_without_temp_tables_or_data_loss(self):
        for prefix in ("ALTER TABLE COLLECTION_CELLS__R64_NEW", "CREATE INDEX IF NOT EXISTS IDX_COLLECTION_CELLS_DAILY"):
            self.db = self.root / (prefix.split()[0]+".db")
            before = seed(self.db)
            schema = "SELECT type,name,sql FROM sqlite_schema WHERE tbl_name='collection_cells' ORDER BY name"
            original = self.rows(schema)
            class Broken(sqlite3.Connection):
                def execute(self, stmt, *args):
                    if stmt.strip().upper().startswith(prefix):
                        raise RuntimeError("injected DDL fault")
                    return super().execute(stmt, *args)
            @contextmanager
            def fault(path):
                with closing(sqlite3.connect(path, factory=Broken)) as c:
                    yield c
            with patch.object(ledger, "managed_observation_connection", fault):
                with self.assertRaisesRegex(RuntimeError, "injected DDL fault"):
                    ledger.init_collection_ledger(self.db)
            self.assertEqual(self.rows("SELECT name FROM sqlite_schema WHERE name GLOB 'collection_cells__*'"), [])
            self.assertEqual(self.rows(schema), original)
            self.assertEqual(self.rows(HIST), before)
            self.assertEqual(self.rows("SELECT seq FROM sqlite_sequence WHERE name='collection_cells'"), [(90,)])
            ledger.init_collection_ledger(self.db)
            self.assertEqual(self.record("after-fault"), [("reused", KIND)])

    def test_g04_producer_to_plan_to_migrated_ledger_to_research_basket_end_to_end_without_false_partial(self):
        before = seed(self.db)
        self.offline_source()
        def http(url, *, params, timeout):
            day = params["departureDate"]
            if day == DEPART:
                raise AssertionError("unexpected live HTTP for cached slot")
            return Mock(status_code=200, text="offline", json=Mock(return_value=raw_offer(day)))
        get = self.enterContext(patch("requests.get", side_effect=http))
        usage = self.root/"api_usage.json"
        api_usage.initialize_usage_ledger(usage)
        settings = dict(source_quota_budget={"juhe":550}, source_quota_low_remaining_threshold=50,
                        research_basket_enabled=True, research_basket_strategy="cohort_v2",
                        research_cohort_v2_gates={"backup_evidence_max_age_days":30})
        for name,value in {
            "load_collection_settings":settings, "_load_active_subscriptions_for_research":[],
            "inspect_research_migrations":dict(timestamp_ready=True,lineage_ready=True,old_data_readable=True),
            "load_backup_evidence":_ready_backup_evidence(),
            "_simulate_runtime_quota":dict(complete=True,expected_days_remaining=30,worst_case_days_remaining=20,
                                          remaining_after_research=500,monitoring_reserve=400,quota_remaining=500,research_available=100),
            "log_retention_dry_run":None
        }.items():
            self.enterContext(patch.object(basket_collect, name, return_value=value))
        produced = {}
        def observe(*args, **kwargs):
            result, status, kind = request_cache.cached_fetch(*args, **kwargs)
            produced[args[3]] = (status, kind)
            return result, status, kind
        self.enterContext(patch.object(collection_plan, "cached_fetch", side_effect=observe))
        state_path = self.root/"basket_state.json"
        summary = basket_collect.run_basket(today=DAY, state_path=state_path, db_path=self.db,
            usage_path=usage, source_builder=Mock(return_value=([self.source], [])),
            singleflight_lock_path=self.root/"collection.lock")
        self.assertFalse(summary["ledger_degraded"], summary)
        self.assertTrue(summary["research_progress_applied"])
        self.assertEqual((summary["status"],summary["failed"],summary["success"]), ("ok",0,6))
        self.assertEqual(produced[DEPART], ("cache",KIND))
        self.assertEqual(get.call_count, 5)
        rows = self.rows("SELECT depart_date,execution_status,reuse_kind FROM collection_cells WHERE round_id=?",
                         (summary["round_id"],))
        self.assertEqual([(s,k) for d,s,k in rows if d==DEPART], [("reused",KIND)])
        self.assertEqual([(s,k) for d,s,k in rows if d!=DEPART], [("success",None)]*5)
        probes = json.loads(state_path.read_text(encoding="utf-8"))["research_cohort_v2"]["probes"]
        self.assertEqual([probes[f"probe_{n}"]["probe_valid_n"] for n in range(1,5)], [0,1,1,1])
        self.assertEqual(self.rows(HIST), before)


class TestTrack3EvidenceQualificationAndLegacyRunningPreservation(Isolated, unittest.TestCase):
    def test_g05_internal_source_cache_preserves_original_timestamp_and_never_promotes_to_qualified_research_or_r35_sample(self):
        seed(self.db)
        self.offline_source()
        get = self.enterContext(patch("requests.get", side_effect=AssertionError("unexpected live HTTP")))
        state = {}
        schedule = research_cohort.prepare_research_requests(state, today=DAY, user_monitor_dates=set())
        item = next(r for r in schedule.requests if r["slot"]=="probe_1")
        def cached_round(rid):
            request_cache.reset_for_tests(self.root/"outer")
            tokens = obs.set_current_round(rid, self.db)
            try:
                plan = collection_plan.CollectionPlan()
                self.request(plan)
                report = plan.execute()
            finally:
                obs.reset_current_round(tokens)
            self.assertFalse(report.ledger_degraded)
            outcome, = report.outcomes
            self.assertEqual((outcome.cache_status,outcome.reuse_kind), ("cache",KIND))
            return outcome
        for n in range(5):
            rid = f"cache-{n}"
            outcome = cached_round(rid)
            result = outcome.result
            self.assertEqual(result["collected_at"], T0.isoformat())
            self.assertEqual([f["collected_at"] for f in result["flights"]], [T0.isoformat()])
            self.assertIs(result["evidence_qualified"], False)
            self.assertEqual(result["evidence_unqualified_reason"], "internal_source_cache_unverified")
            daily = ledger.load_daily_collection_state(round_id=rid, origin_airport=ORIG, dest_airport=DEST,
                depart_date=DEPART, cabin_class="economy", route_type="international", db_path=self.db)
            self.assertEqual(daily["state"], "degraded")
            outcomes = research_cohort.apply_research_round_outcomes(state, requests=[item], round_id=rid, today=DAY, db_path=self.db)
            self.assertEqual(outcomes, [{"slot":"probe_1","state":"degraded"}])
        probe = state["research_cohort_v2"]["probes"]["probe_1"]
        self.assertEqual((probe["probe_valid_n"],probe["target_index"]), (0,0))
        self.assertEqual(self.rows("SELECT DISTINCT observed_at,observed_at_utc FROM observations"),
                         [(T0.isoformat(),T0.astimezone(timezone.utc).isoformat())])
        for kind in (KIND, "in_round_cache", "persistent_cache", "panel", None):
            row = dict(source="juhe",execution_status="reused",reuse_kind=kind,valid_result_count=1)
            self.assertEqual(ledger.derive_daily_cell_state([row], {"juhe"}), "degraded" if kind==KIND else "valid")

        opts = dict(route="上海-大阪",airport_pair="PVG-KIX",min_sample=1,include_degraded=False)
        curve = tcurve.build_tcurve(self.db, **opts)
        self.assertEqual((curve["degraded_count"],curve["included_cell_count"],curve["qualified_cell_count"]), (1,0,0))
        data = FlightAggregator([self.source], [], route_type="international").collect_from_outcomes(
            ORIG,DEST,DEPART,[outcome],passengers={"adult":1},cabin_classes=["economy"],route_type="international")
        offer = analyzer.build_current_low_price_offer(
            dict(origin="上海",destination="大阪",depart_date=DEPART), {"outbound":{"roundtrip_candidate_flights":data["flights"]}},
            {"outbound":data},trip_type="one_way",route_type="international",origins=[ORIG],destinations=[DEST],
            passengers={"adult":1},constraint_fp="r64")
        self.assertEqual((offer["can_evaluate_current"],offer["reason"],offer["sample_delta"]),
                         (False,"quote_provenance_unverified",0))
        prices = self.root/"prices.db"
        storage.init_low_price_alert_schema(prices)
        if offer["can_evaluate_current"]:
            storage.evaluate_and_persist_low_price_alert(offer, db_path=prices)
        with closing(sqlite3.connect(prices)) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM low_price_alert_observations_v1").fetchone(), (0,))
        self.record("fresh-same-day", kind=None)
        cached_round("later-cache")
        curve = tcurve.build_tcurve(self.db, **opts)
        self.assertEqual((curve["included_cell_count"],curve["collection_state_counts"]), (1,{"valid":1}))
        get.assert_not_called()

    def test_g06_legacy_running_and_planned_anomaly_rows_are_preserved_verbatim_without_fake_repair(self):
        seed(self.db)
        with closing(sqlite3.connect(self.db)) as c, c:
            for i, rid, status, started in [(1,"legacy-interrupted-1","running",T0.isoformat()),(2,"legacy-planned-1","planned",None)]:
                c.execute("UPDATE collection_cells SET round_id=?,execution_status=?,reuse_kind=NULL,started_at_utc=? WHERE id=?",
                          (rid,status,started,i))
            before = c.execute(HIST).fetchall()
        ledger.init_collection_ledger(self.db)
        self.assertEqual(self.record("r64-current"), [("reused",KIND)])
        self.assertEqual(self.rows(HIST), before)


class TestTrack4Guards(Isolated, unittest.TestCase):
    def test_g07_protected_files_r63_guard_chain_and_sqlite_connect_registry_remain_exact(self):
        r63.TestTrack4Guards("test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact").debug()
        for name, expected in PROTECTED.items():
            self.assertEqual(r63.digest((r63.ROOT/name).read_text(encoding="utf-8")), expected, name)
        lifecycle.SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry").debug()

    def test_g08_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        r63.TestTrack4Guards("test_g10_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()
