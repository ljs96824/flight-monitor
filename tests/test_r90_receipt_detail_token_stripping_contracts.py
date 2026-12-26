"""Receipt persistence is factual; shared detail tokens belong to the send copy only."""
import ast
from contextlib import closing, contextmanager, ExitStack, redirect_stdout
from copy import deepcopy
import hashlib
from html import unescape
import io
import json
import logging
import os
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import api_usage
import config_loader
import delivery_receipts as receipts
import main
import notifier
import plan_tracker
import pushplus_sections as push
import runtime_backup
import runtime_restore
import storage
import web_form


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
SID = "123e4567-e89b-42d3-a456-426614174000"
SITE = "https://r90.example.invalid"
DETAIL = "/detail?sub=" + SID
URL = SITE + DETAIL
TOKEN = "tok_r90_initial_canary"
OLD = "tok_r90_old_revoked"
NEW = "tok_r90_new_active"
LEGACY = "legacy_pre_r90_tok"
EMAIL = "recipient@example.invalid"
ENV_KEY = "SHARED_DETAIL_TOKEN"
PROTECTED = {'web_form.py': (132908, 'e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9'),
 'notification_config.py': (1941, 'df145e6ce9191d5a71beb5595a965d2f7e53db0822bef609a9778dc5d06dc452'),
 'form_structure.py': (54341, 'dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe'),
 'form_pages.py': (77998, 'f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02'),
 'companion_constraints.py': (3037, 'a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b'),
 'constraint_summary.py': (3595, 'ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b'),
 'constraint_fingerprint.py': (11459, 'b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9'),
 'cabin_allocation.py': (7001, '4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc'),
 'domestic_fare_rules.py': (8262, '73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44'),
 'mixed_cabin.py': (12079, 'cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2'),
 'price_estimator.py': (24491, '9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f'),
 'pricing.py': (5055, 'fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390'),
 'email_notifier.py': (12567, '9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89'),
 'subscription_preflight.py': (5492, 'e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6'),
 'api_usage.py': (28180, '2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b'),
 'config_loader.py': (8088, '198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0'),
 'runtime_backup.py': (47264, '9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb'),
 'runtime_restore.py': (37529, 'd966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1'),
 'analyzer.py': (583835, 'c2fcf686f2eebc736cbd4e69338d413367f0b1d6c0c1756a96d26e1cfd498988'),
 'storage.py': (47792, '551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3'),
 'plan_tracker.py': (47076, 'b139465d01cf1f6e430f805a28aefb86b1085f0915825844c4409d16556f8f11'),
 'detail_access.py': (2111, 'bd30acf1dfd151ba743fd05afdf0780d8c72c1fc8627a5e5c6e89c2955778d01'),
 'notifier.py': (678109, '11039470d364dada701884ddb9cb76f376b8803a7edf7c238d509c23b89a4190'),
 'pushplus_sections.py': (7095, 'abf8cca6a3425fad20eb36bfd010587f7b8a64efa0d758be15f792b391f9b4b2'),
 'subscription_repository.py': (12753, '0744f3ac551fc5505b0592e60c9fafb11b5faa79a53495b94983008c86e8abd6')}
EXTRA = {'form_concepts.py': (37206, 'cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6')}
ENDINGS = {'main.py': 1,
 'delivery_receipts.py': 1,
 'detail_access.py': 1,
 'notifier.py': 18,
 'analyzer.py': 7,
 'runtime_backup.py': 1}
LOCKS = {'notifier.py': {'build_notification_payload': '5db09e4d9d42c04def2766c544eb02f5fed5e24b2cfe0486a34b0c5d3ff14714',
                 'render_email': '1dda41baa9b20b21fd14b3e703cafcd3b4e1cdbeb0150d617d7024f8ab217955',
                 'render_detail_html': 'cefe927d905e3f0cbe32c7f032dc2f81aa988e84a241eac70587175d86a539f6',
                 'render_pushplus_sections': '75f4f4f448dc777f9e763dc8da6f638fd3da24d7cbe64db15791e4ec97b314a6',
                 '_collected_datetime': '8235991c9e49725d09316ead36531767b153e03bb0bb5bf0d443a1cfb1de4f32',
                 '_collected_time_text': 'f1878902bc91e7db22f147ec1eed56f5d1a1da20df0a49103d590b7ebd20c5e4',
                 '_flight_price_text': '50fe13b9098b059e1fb9be1339db5960cd7167cfc74a827142a48bfe7676f6d8',
                 '_message_collected_time': '893f2892334b4dce92dec5b1ad7470be5b5ba2d90c2136b271c25d221f90b0f9',
                 '_flight_is_daytime_enough': 'eabd426ba8b0f0641d069d76d13cb28711cd8a118d64edf369914a95a8db54e6',
                 '_action_zone_label': '77c25445153ddf08491f8faaa891be65d79290eaeaa78a010ad056bb35ae53a8',
                 '_payload_action_range': '2f7bd55acac47b4d307d40fe8321bd666ae3d5d31a63bb6a54a0e61e3c5d4dc4',
                 '_round_trip_combo_tags': '65520009a2ed49aea80a7d53d40861f1611a98546ae0581e7fb60805bdfccf63'},
 'main.py': {'_notification_tcurve': 'fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a',
             '_notification_forecast': 'c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f',
             '_notification_provenance_context': '0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba',
             '_deliver_notification': 'f2d8c073a3271dadde15f04ec1687a6a8d8f0e6070e4eefc5811d9cfef1e55c3',
             '_process_scheduled_subscription': '62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7',
             'load_file_subscriptions': '0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390'},
 'web_form.py': {'build_subscription': 'd9138bc2be4914a303a116b0fe0321eca8443b2a46147ba2335a5622c2305432'},
 'atomic_json_store.py': {'update_json': '78f415d4292bf9b893aaaab9b76573ea32d9c45a5405cd200d452b7ba07e6b02'}}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def empty_metadata(_snapshot):
    return {"permission_quality_round_ids": [], "permission_quality_cells": []}


class ReceiptPrivacyContracts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", PUSHPLUS_TOKEN="", SHARED_DETAIL_TOKEN=""))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", self.root / "absent.yaml"))
        self.enterContext(patch.object(api_usage, "DEFAULT_USAGE_PATH", self.root / "usage.json"))
        self.fixture = read_json(FIXTURES / "frozen_email/economy_payload.json")

    @contextmanager
    def case(self, level, token=TOKEN):
        with ExitStack() as stack:
            self.project = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=self.root)))
            self.data = self.project / "data"
            self.data.mkdir()
            self.subs = self.data / "subscriptions.json"
            self.ledger = self.data / "delivery_receipts.json"
            self.pages = self.data / "payloads"
            self.plans = self.data / "pushed_plans"
            self.output = stack.enter_context(redirect_stdout(io.StringIO()))
            handler = logging.StreamHandler(self.output)
            logging.getLogger().addHandler(handler)
            stack.callback(logging.getLogger().removeHandler, handler)
            stack.enter_context(patch.dict(os.environ, SHARED_DETAIL_TOKEN=token))
            stack.enter_context(receipts.retry_attempt())
            for module, key, path in (
                (storage, "DB_PATH", self.data / "prices.db"),
                (plan_tracker, "DEFAULT_DATA_DIR", self.plans),
                (plan_tracker, "DEFAULT_FEEDBACK_PATH", self.data / "feedback.json"),
                (web_form, "SUBSCRIPTIONS_PATH", self.subs),
                (web_form, "PAGE_PAYLOADS_DIR", self.pages),
                (web_form, "FEEDBACK_PATH", self.data / "feedback.json"),
                (main, "SUBSCRIPTIONS_PATH", self.subs),
                (main, "PAGE_PAYLOADS_DIR", self.pages),
                (main, "DELIVERY_RECEIPTS_PATH", self.ledger),
            ):
                stack.enter_context(patch.object(module, key, path))
            stack.enter_context(patch.object(main, "_pythonanywhere_user", return_value=""))
            stack.enter_context(patch.object(main, "_upload_payload_to_pythonanywhere", return_value=False))
            stack.enter_context(patch.object(main, "feedback_acknowledgement", return_value=""))
            self.mail = stack.enter_context(patch.object(main, "send_email"))
            self.push = stack.enter_context(patch.object(main, "send"))
            self.client = web_form.app.test_client()
            storage.init_db()
            self.subscribe(level)
            yield

    def subscribe(self, level):
        self.sub = dict(subscription_id=SID, notification_goals=dict(method="both", email=EMAIL, privacy_level=level))
        self.subs.write_text(json.dumps([self.sub]), encoding="utf-8")

    def deliver(self, email=True, plus=True, returning=False):
        self.mail.reset_mock()
        self.push.reset_mock()
        self.mail.return_value = email
        self.push.side_effect = TimeoutError() if plus == "timeout" else None
        self.push.return_value = plus is True
        flight = deepcopy(self.fixture["recommended_plans"][0]["outbound_flight"])
        flight["booking_options"][0]["url"] = "https://booking.example.invalid/flights"
        route = dict(origin="PVG", destination="KIX", depart_date=flight["departure_date"],
                     subscription_id=SID, subscription_form_url=SITE, round_trip=False)
        if returning:
            route.update(processing_phase="return_only", phase_label="返程阶段", original_outbound_date="2026-09-25")
        sent = main._deliver_notification(self.sub, "PVG-KIX", {
            "route_info": route,
            "analysis_result": {"all_flights": [flight], "economy_recommendations": [flight]},
        })
        self.assertEqual(sent, email or plus is True)
        self.mail.assert_called_once()
        self.push.assert_called_once()
        return receipts.read_ledger(self.ledger)["events"][-1]

    def retry(self, expected):
        for mock in (self.mail, self.push):
            mock.reset_mock()
            mock.side_effect = None
            mock.return_value = True
        result = main.compensate_pending_notifications(self.ledger, self.subs)
        self.assertEqual(result["compensated"], expected, result)
        self.assertEqual(self.mail.call_count + self.push.call_count, expected)
        return receipts.read_ledger(self.ledger)["events"][-1]

    def messages(self):
        return ([unescape(call.args[2]) for call in self.mail.call_args_list]
                + [unescape(push.prepare_push_render(call.args[0]).content) for call in self.push.call_args_list])

    def assert_links(self, level, token):
        self.assertTrue(self.messages())
        for text in self.messages():
            if level != "full":
                self.assertEqual("已脱敏" in text, level == "redacted")
                self.assertEqual("价格区间:" in text, level == "redacted")
                for value in ("/detail?", "token=", TOKEN):
                    self.assertFalse(value in text, value)
                continue
            suffix = "&token=" + token if token else ""
            self.assertTrue(URL + suffix in text, level)
            self.assertEqual(self.client.get(DETAIL + suffix).status_code, 200)
            if token:
                for invalid in ("", "&token=wrong"):
                    self.assertEqual(self.client.get(DETAIL + invalid).status_code, 404)
            else:
                self.assertFalse("token=" in text)

    def assert_clean(self, raw, name):
        for value in (TOKEN, OLD, NEW, LEGACY, "token="):
            self.assertEqual(raw.count(value.encode("utf-8")), 0, name)

    def backup(self, name, **options):
        with closing(sqlite3.connect(self.data / "observations.sqlite3")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS observations (id INTEGER PRIMARY KEY)")
            db.commit()
        (self.data / "api_usage.json").write_text('{"dates": {}}', encoding="utf-8")
        config = dict(
            source_quota_budget={"juhe": {
                "packs": [dict(id="fixture", added=100, added_at="2026-08-01")],
                "reconciliation": dict(checked_at="2026-08-02", console_remaining=90),
                "reserve": dict(epoch_started_at="2026-08-01T00:00:00+08:00", target_date="2026-10-01"),
            }},
            RESEARCH_BASKET_ENABLED=False, RESEARCH_BASKET_STRATEGY="cohort_v2",
            paused_research_routes=[], subscriptions=[],
        )
        (self.data / "runtime_config.yaml").write_text(json.dumps(config), encoding="utf-8")
        result = runtime_backup.create_runtime_backup(
            project_root=self.project, output_dir=self.root / name, data_root=self.data,
            lock_path=self.project / "gate.lock", permission_metadata_builder=empty_metadata, **options,
        )
        return Path(result["archive_path"])

    def test_g01_initial_delivery_links_are_ephemeral_even_on_timeout(self):
        for level in ("full", "redacted", "minimal"):
            for outcome, state in ((True, "none"), (False, "pending"), ("timeout", "manual_review_blocked")):
                with self.case(level):
                    event = self.deliver(plus=outcome, returning=outcome is False)
                    self.assertEqual(event["channels"]["pushplus"]["compensation_state"], state)
                    self.assertTrue(event["snapshot_persisted"])
                    self.assert_links(level, TOKEN)
                    page = self.pages / (SID + ".json")
                    self.assertEqual(read_json(page)["payload"]["detail_url"], URL)
                    plans = list(self.plans.rglob("*.json"))
                    self.assertTrue(plans)
                    with closing(sqlite3.connect(storage.DB_PATH)) as db:
                        self.assertGreater(db.execute("SELECT COUNT(*) FROM push_snapshots").fetchone()[0], 0)
                    for path in [page, storage.DB_PATH, *plans, self.ledger]:
                        self.assert_clean(path.read_bytes(), path.name)
                    self.assert_clean(self.output.getvalue().encode("utf-8"), "logs")
                    self.assertEqual(event["delivery_payload"]["detail_url"], URL)

    def test_g02_backups_and_forensic_capture_exclude_secrets_and_keep_the_ledger(self):
        with self.case("full"):
            self.deliver()
            self.deliver(plus=False)
            expected = receipts.read_ledger(self.ledger)
            self.assertEqual([e["channels"]["pushplus"]["compensation_state"]
                              for e in expected["events"]], ["none", "pending"])
            for name, options in (("with", dict(include_payloads=True)), ("without", dict(include_payloads=False)),
                                  ("forensic", dict(forensic=True))):
                archive = self.backup(name, **options)
                with tarfile.open(archive, "r:gz", encoding="utf-8") as bundle:
                    files = {m.name: bundle.extractfile(m).read() for m in bundle if m.isfile()}
                self.assertIn("manifest.json", files)
                self.assertEqual(any(k.endswith("/payloads/" + SID + ".json") for k in files), name != "without")
                for member, raw in files.items():
                    self.assert_clean(raw, member)
                destination = self.root / ("restored-" + name)
                if name == "forensic":
                    # A forensic image is evidence only. Read its isolated ledger, never install it.
                    with self.assertRaises(runtime_restore.ManifestVerificationError):
                        runtime_restore.restore_runtime_backup(archive, destination=destination)
                    restored = self.root / "forensic-ledger.json"
                    restored.write_bytes(files["raw_data/delivery_receipts.json"])
                else:
                    result = runtime_restore.restore_runtime_backup(archive, destination=destination)
                    self.assertEqual(result["status"], "verified")
                    restored = destination / "state/delivery_receipts.json"
                self.assertEqual(receipts.read_ledger(restored), expected)

    def test_g03_retry_uses_original_privacy_and_never_enriches_minimal(self):
        for level, current in (("full", "full"), ("redacted", "redacted"),
                               ("minimal", "minimal"), ("minimal", "full")):
            with self.case(level):
                self.deliver(email=False, plus=False)
                self.assert_clean(self.ledger.read_bytes(), "pre")
                self.subscribe(current)
                with patch.object(main, "_raw_delivery_payload_with_detail_token",
                                  wraps=main._raw_delivery_payload_with_detail_token) as enrich:
                    event = self.retry(2)
                if level == "minimal":
                    enrich.assert_not_called()
                self.assertEqual((self.mail.call_count, self.push.call_count), (1, 1))
                self.assert_links(level, TOKEN)
                self.assertEqual(event["delivery_payload"]["detail_url"], URL)
                self.assert_clean(self.ledger.read_bytes(), "post")

    def test_g04_retry_observes_live_rotation_and_revocation(self):
        for current in (NEW, ""):
            with self.case("full", OLD):
                self.deliver(plus=False)
                original = self.ledger.read_bytes()
                os.environ[ENV_KEY] = current
                self.retry(1)
                self.push.assert_called_once()
                self.assertFalse(any(OLD in msg for msg in self.messages()))
                self.assert_links("full", current)
                if current:
                    self.assertEqual(self.client.get(DETAIL + "&token=" + OLD).status_code, 404)
                self.assert_clean(original, "pre")
                self.assert_clean(self.ledger.read_bytes(), "post")

    def test_g05_attempt_event_and_storage_boundaries_are_independent_copies(self):
        strip = getattr(receipts, "strip_detail_token_from_payload", None)
        self.assertTrue(callable(strip))
        self.assertIsNone(strip(None))
        other = [{"value": 1}]
        self.assertIsNot(strip(other)[0], other[0])
        prefix = SITE + "/detail?"
        for link, expected in (
            (URL + "&token=" + TOKEN, URL),
            (prefix + "token=x&sub=" + SID + "&view=1#frag", URL + "&view=1#frag"),
            (URL + "&v=&token=%26%23%3D%20&v=2&token=x#top", URL + "&v=&v=2#top"),
            (URL + "&text=a%20b#frag", URL + "&text=a%20b#frag"),
            ("", ""),
        ):
            payload = {"detail_url": link, "nested": {"n": 1}}
            before = deepcopy(payload)
            clean = strip(payload)
            self.assertEqual(clean["detail_url"], expected)
            clean["nested"]["n"] = 2
            self.assertEqual(payload, before)
            with receipts.retry_attempt():
                for args in ((payload,), (payload, dict(payload, second=True))):
                    receipts.begin_attempt(*args)
                    frame = receipts.take_attempt()
                    for key in ("raw_payload", "delivery_payload"):
                        self.assertEqual(frame[key]["detail_url"], expected)
                        self.assertIsNot(frame[key]["nested"], payload["nested"])
                    self.assertEqual("second" in frame["delivery_payload"], len(args) == 2)
                    self.assert_clean(json.dumps(frame).encode(), "frame")
                frame["delivery_payload"] = payload
                event = receipts.new_event(
                    frame, subscription_id=SID, subscription_label="test", route="PVG-KIX",
                    method="both", recipient_email=EMAIL, pushplus_title="test",
                    email_sent=False, pushplus_sent=False, aborted=None, error_channel=None,
                )
                self.assertEqual(event["delivery_payload"]["detail_url"], expected)
                self.assertIsNot(event["delivery_payload"]["nested"], payload["nested"])
                path = self.root / "events.json"
                receipts.store_event(event, path)
                self.assert_clean(path.read_bytes(), "events")
                self.assertEqual(payload, before)
        raw = {"detail_url": URL + "&token=" + OLD}
        with receipts.retry_attempt():
            outbound = main.delivery_payload_with_detail_token(raw, token=NEW)
            self.assertEqual(outbound["detail_url"], URL + "&token=" + NEW)
            self.assertEqual(raw["detail_url"], URL + "&token=" + OLD)
            self.assert_clean(json.dumps(receipts.take_attempt()).encode(), "wrapper")

    def test_g06_legacy_backup_restores_verbatim_but_retry_and_baseline_drop_old_token(self):
        for index, current in enumerate(("", NEW)):
            with self.case("full", ""):
                self.deliver(email=False, plus=False)
                ledger = receipts.read_ledger(self.ledger)
                self.assertEqual(ledger["schema_version"], "delivery_receipts_v1")
                ledger["events"][0]["delivery_payload"]["detail_url"] = URL + "&token=" + LEGACY
                receipts.write_ledger(self.ledger, ledger)
                original = self.ledger.read_bytes()
                self.assertEqual(receipts.read_ledger(self.ledger), ledger)
                self.assertEqual(self.ledger.read_bytes(), original)
                archive = self.backup("legacy-" + str(index))
                frozen = archive.read_bytes()
                self.ledger.unlink()
                restored = runtime_restore.restore_to_production(
                    archive, force_production=True, confirmation="RESTORE", project_root=self.project,
                    pre_restore_output_dir=self.root / ("rollback-" + str(index)),
                    lock_path=self.project / "gate.lock", permission_metadata_builder=empty_metadata,
                )
                self.assertEqual(restored["status"], "restored_to_production")
                self.assertEqual(self.ledger.read_bytes(), original)
                self.assertEqual(receipts.read_ledger(self.ledger), ledger)
                os.environ[ENV_KEY] = current
                with patch.object(main, "persist_notification_payload", wraps=main.persist_notification_payload) as save:
                    event = self.retry(2)
                self.assertFalse(any(LEGACY in text for text in self.messages()))
                self.assert_links("full", current)
                save.assert_called_once()
                self.assertEqual(save.call_args.args[0]["detail_url"], URL)
                self.assertTrue(event["snapshot_persisted"])
                self.assert_clean(storage.DB_PATH.read_bytes(), "prices.db")
                plans = list(self.plans.rglob("*.json"))
                self.assertTrue(plans)
                for path in plans:
                    self.assert_clean(path.read_bytes(), path.name)
                self.assertEqual(archive.read_bytes(), frozen)

    def test_g07_module_bytes_endings_and_function_locks(self):
        self.assertEqual((len(PROTECTED), len(EXTRA), len(ENDINGS), sum(map(len, LOCKS.values()))), (25, 1, 6, 20))
        for name, expected in (PROTECTED | EXTRA).items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), digest(raw)), expected, name)
        for name, count in ENDINGS.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), count, name)
        for name, methods in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            for fn, expected in methods.items():
                node, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn]
                self.assertEqual(digest(ast.get_source_segment(source, node).encode("utf-8")), expected, fn)

    def test_g08_frozen_carriers_two_form_pages_and_roundtrip(self):
        from tests.test_return_phase_processing import ReturnPhaseProcessingTest

        for content, size, sha in (
            (notifier.render_email(deepcopy(self.fixture))[1],
             53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            (push.prepare_push_render(notifier.render_pushplus_sections(deepcopy(self.fixture))).content,
             5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            (notifier.render_detail_html(deepcopy(self.fixture)),
             54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        ):
            raw = content.encode("utf-8")
            self.assertEqual((len(raw), digest(raw)), (size, sha))
        scenarios = read_json(FIXTURES / "form_normalization_baseline_v1.json")["scenarios"]
        self.assertEqual(len(scenarios), 11)
        for name, case in scenarios.items():
            for page in ("quick", "full"):
                form = MultiDict((k, str(v)) for k, values in case["form_input"].items()
                                 for v in (values if isinstance(values, list) else [values]))
                form["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        result = unittest.TestResult()
        unittest.TestSuite([ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
