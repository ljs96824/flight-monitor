"""R82: conflicting teams stay editable without bypassing passenger validation."""

import ast
import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
from unittest.mock import patch
from uuid import uuid4

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

from werkzeug.datastructures import MultiDict

import form_pages
import main
import test_form_ux3_two_pages as ux
import web_form
from tests import test_r63_form_validation_and_quick_update_contracts as r63
from tests import test_r67_business_team_passenger_authority_contracts as r67
from tests import test_r80_fare_verification_and_scenario_baggage_contracts as r80
from tests import test_r81_unbounded_budget_and_above_target_copy_contracts as r81


ROOT = Path(__file__).resolve().parents[1]
TOTAL_ERROR = "出行总人数与团队人数不一致"
TEAM_ERROR = "团队人数必须是大于等于0的整数"
PROTECTED = {
    **{k: v for k, v in r80.PROTECTED.items() if k not in ("web_form.py", "form_pages.py")},
    "analyzer.py": (583835, "c2fcf686f2eebc736cbd4e69338d413367f0b1d6c0c1756a96d26e1cfd498988"),
    "notifier.py": (678109, "11039470d364dada701884ddb9cb76f376b8803a7edf7c238d509c23b89a4190"),
}


def team_record(kind, token=20):
    record = web_form.build_subscription(r67.form(ux2_concept_form="true"))
    record["subscription_id"] = str(uuid4())
    record["id"] = kind
    if kind in ("legacy", "adult", "composition", "total"):
        record = r67.legacy_team(record)
    if kind == "total":
        record["basic"]["passenger_count"] = 5
    for key in ("preferences", "soft_preferences"):
        if kind == "adult":
            record[key]["passengers"]["adult"] = 3
        elif kind == "composition":
            record[key]["passengers"]["child"] = 2
    for key in ("constraints", "hard_constraints"):
        record[key]["team_passenger_count"] = token
        if kind == "seats":
            record[key].update(cabin_arrangement="mixed", business_seats=2, economy_seats=6)
            record[key].pop("cabin_allocation", None)
    return record


def submission(html):
    parser = ux._FormSubmissionParser()
    parser.feed(html)
    return MultiDict(parser.items)


# Supply only DOM plumbing. All synchronization and event bindings come from the page.
NODE_DRIVER = r"""
const {script, inputs, actions} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
for (const input of inputs) {
    input.listeners = {};
    input.addEventListener = (event, fn) => (input.listeners[event] ??= []).push(fn);
}
const first = name => inputs.find(input => input.name === name);
const form = {
    elements: {namedItem: first},
    querySelectorAll: selector => inputs.filter(i => selector === '[name="' + i.name + '"]'),
    addEventListener() {},
};
const document = {
    body: {dataset: {pageMode: 'full'}},
    getElementById: id => id === 'subscription-form' ? form : null,
    querySelector: () => null, querySelectorAll: () => [],
};
require('vm').runInNewContext(script, {
    document,
    window: {clearTimeout() {}, setTimeout() { return 0; }},
    fetch: async () => ({json: async () => ({})}),
});
const adults = [];
for (const [name, value] of actions) {
    const input = name === 'travel_scenario'
        ? inputs.find(i => i.name === name && i.value === value)
        : first(name);
    if (input.type === 'checkbox') {
        input.checked = name === 'travel_scenario' ? !input.checked : value;
    } else {
        input.value = value;
    }
    const event = input.type === 'checkbox' ? 'change' : 'input';
    for (const listener of input.listeners[event] ?? []) listener({target: input});
    adults.push(first('adult_count').value);
}
process.stdout.write(JSON.stringify({
    adults, team: first('team_passenger_count').value,
    scenarios: inputs.filter(i => i.name === 'travel_scenario' && i.checked).map(i => i.value),
    sameDay: first('same_day_round_trip').checked,
}));
"""

BUSINESS = ("travel_scenario", "business")
TOURISM = ("travel_scenario", "tourism")
TEAM = ("team_passenger_count", "20")
CLEAR = ("team_passenger_count", "")


class TeamEditorContracts(r63.FormContract):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(main, "SUBSCRIPTIONS_PATH", self.path))
        self.enterContext(patch.object(main, "RUNTIME_SETTINGS_PATH", self.path.with_suffix(".yaml")))
        for module in (main, web_form):
            self.enterContext(patch.object(module, "safe_log"))

    def seed(self, record):
        self.path.write_text(json.dumps([record], ensure_ascii=False), encoding="utf-8")
        return record["subscription_id"]

    def get_page(self, url, status=200):
        before = self.path.read_bytes() if self.path.exists() else None
        try:
            response = self.client.get(url)
        except AssertionError:
            raise
        except Exception as exc:
            self.fail(f"GET {url} raised {type(exc).__name__}: {exc}")
        self.assertEqual(response.status_code, status, url)
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)
        return response

    def edit(self, uid):
        return self.get_page("/settings?edit=" + uid).get_data(as_text=True)

    def assert_isolated(self, cue):
        failures = []
        self.assertEqual(main.load_file_subscriptions(failures=failures), [])
        self.assertEqual(len(failures), 1)
        self.assertIn(cue, failures[0]["error"])

    def assert_conflict(self, html, cue):
        self.assertIn('<div class="server-error" role="alert">' + cue, html)
        dom = ux._Dom()
        dom.feed(html)
        group, = [d for d in dom.attributes(tag="details") if d.get("id") == "group-business-travel"]
        self.assertIn("open", group)
        self.assertNotIn("hidden", group)
        return {d["name"]: d for d in dom.attributes(tag="input", name="name")}

    def assert_saved(self, values, uid=None):
        response = self.client.post("/subscribe", data=values)
        self.assertEqual(response.status_code, 302)
        saved, = self.saved()
        self.assertEqual(response.location, "/success?subscription_id=" + saved["subscription_id"])
        if uid:
            self.assertEqual(saved["subscription_id"], uid)
        failures = []
        loaded = main.load_file_subscriptions(failures=failures)
        self.assertEqual(failures, [])
        self.assertEqual(len(loaded), 1)
        return saved

    def test_g01_edit_entry_renders_adult_and_composition_team_conflicts_without_500_or_disk_mutation(self):
        for kind, cue, adult, child in (
            ("adult", r67.ADULT_ERROR, "3", "0"),
            ("composition", r67.COMPOSITION_ERROR, "1", "2"),
        ):
            uid = self.seed(team_record(kind))
            self.assert_isolated(cue)
            self.assertEqual(self.get_page("/?edit=" + uid, 302).location, "/settings?edit=" + uid)
            inputs = self.assert_conflict(self.edit(uid), cue)
            self.assertEqual(inputs["adult_count"]["value"], adult)
            self.assertEqual(inputs["child_count"]["value"], child)
            self.assertEqual(inputs["team_passenger_count"]["value"], "20")

    def test_g02_edit_entry_projects_conflicting_stored_total_and_malformed_team_tokens_visibly(self):
        uid = self.seed(team_record("total"))
        self.assert_isolated(TOTAL_ERROR)
        inputs = self.assert_conflict(self.edit(uid), TOTAL_ERROR)
        self.assertEqual(inputs["adult_count"]["value"], "5")
        self.assertEqual(inputs["team_passenger_count"]["value"], "20")
        for token, text, field_type in (
            ("abc", "abc", "text"), (1.5, "1.5", "number"), (True, "true", "text"), (-2, "-2", "number"),
        ):
            uid = self.seed(team_record("bad", token))
            self.assert_isolated(TEAM_ERROR)
            team = self.assert_conflict(self.edit(uid), TEAM_ERROR)["team_passenger_count"]
            self.assertEqual((team["value"], team["type"]), (text, field_type))
            self.assertEqual(team.get("min"), "0" if field_type == "number" else None)

    def test_g03_edit_entry_surfaces_mixed_cabin_seat_total_conflict_while_healthy_and_legacy_teams_stay_clean(self):
        uid = self.seed(team_record("seats"))
        self.assert_isolated(r67.SEAT_ERROR)
        inputs = self.assert_conflict(self.edit(uid), r67.SEAT_ERROR)
        self.assertEqual((inputs["business_seats"]["value"], inputs["economy_seats"]["value"]), ("2", "6"))
        for kind in ("healthy", "legacy"):
            html = self.edit(self.seed(team_record(kind)))
            self.assertNotIn('role="alert"', html)
            fields = submission(html)
            self.assertEqual((fields["adult_count"], fields["team_passenger_count"]), ("20", "20"))

    def test_g04_unfixed_conflict_repost_fails_closed_400_and_repaired_repost_restores_loader_health_and_uid(self):
        for kind in ("adult", "composition", "total", "bad", "seats"):
            uid = self.seed(team_record(kind, "abc" if kind == "bad" else 20))
            fields = submission(self.edit(uid))
            self.assertEqual(fields["subscription_index"], uid)
            before = self.path.read_bytes()
            self.start.reset_mock()
            self.assertEqual(self.client.post("/subscribe", data=fields).status_code, 400, kind)
            self.assertEqual(self.path.read_bytes(), before)
            self.start.assert_not_called()
            if kind == "seats":
                fields.setlist("cabin_business_types", ["adult"])
                fields["cabin_allocation_ui"] = "types"
            elif kind == "adult":
                fields["adult_count"] = "20"
            elif kind == "total":
                fields.setlist("travel_scenario", ["tourism"])
            else:
                fields["team_passenger_count"] = ""
            self.assert_saved(fields, uid)

    def drive(self, html, actions, expected):
        script, = re.findall(r"<script>(.*?)</script>", html, re.S)
        dom = ux._Dom()
        dom.feed(html)
        fields = submission(html)
        inputs = [
            dict(name=d["name"], value=d.get("value", ""), type=d["type"], checked="checked" in d)
            for d in dom.attributes(tag="input", name="name")
            if d["name"] in ("travel_scenario", "team_passenger_count", "adult_count", "child_count",
                             "elderly_count", "infant_count", "same_day_round_trip", "monitor_mode",
                             "invoice_context", "invoice_needed", "invoice_special_vat", "invoice_cabin_limit")
        ]
        inputs.append(dict(name="trip_natures", selectedOptions=[{"value": v} for v in fields.getlist("trip_natures")]))
        node = shutil.which("node")
        self.assertIsNotNone(node)
        result = subprocess.run(
            [node, "-e", NODE_DRIVER], input=json.dumps(dict(script=script, inputs=inputs, actions=actions)),
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state["adults"], expected, actions)
        self.assertFalse(state["sameDay"])
        fields.setlist("travel_scenario", state["scenarios"])
        fields["adult_count"] = state["adults"][-1]
        fields["team_passenger_count"] = state["team"]
        if not fields["subscription_index"]:
            fields["destination"] = "北京"
            fields["depart_date"] = r67.DEPART
            fields["round_trip"] = "false"
        return fields

    def check_submit(self, values, count):
        saved = self.assert_saved(values, values["subscription_index"])
        self.assertEqual(saved["basic"]["passenger_count"], count)
        self.assertEqual(saved["preferences"]["passengers"]["adult"], count)
        self.assertIsNone(saved["hard_constraints"]["team_passenger_count"])

    def test_g05_client_exit_business_reverts_auto_synced_team_adults_without_leaking_into_nonbusiness_submit(self):
        fresh = self.get_page("/settings").get_data(as_text=True)
        fields = self.drive(fresh, [BUSINESS, TEAM, BUSINESS, TOURISM], ["1", "20", "1", "1"])
        self.check_submit(fields, 1)
        saved = self.edit(self.seed(team_record("healthy")))
        self.check_submit(self.drive(saved, [BUSINESS, TOURISM], ["1", "1"]), 1)
        self.drive(fresh, [BUSINESS, ("same_day_round_trip", True), TEAM, BUSINESS,
                           ("same_day_round_trip", False)], ["1", "1", "20", "20", "1"])

    def test_g06_client_exit_business_preserves_manual_adult_counts_across_fresh_override_and_conflict_recovery(self):
        fresh = self.get_page("/settings").get_data(as_text=True)
        for actions, expected in (
            ([("adult_count", "3"), BUSINESS, BUSINESS], ["3", "3", "3"]),
            ([BUSINESS, TEAM, ("adult_count", "4"), BUSINESS, TOURISM], ["1", "20", "4", "4", "4"]),
            ([BUSINESS, TEAM, CLEAR], ["1", "20", "1"]),
        ):
            self.path.unlink(missing_ok=True)
            self.check_submit(self.drive(fresh, actions, expected), int(expected[-1]))
        for actions in ([CLEAR], [BUSINESS, TOURISM]):
            conflict = self.edit(self.seed(team_record("adult")))
            self.check_submit(self.drive(conflict, actions, ["3"] * len(actions)), 3)

    def test_g07_untouched_protected_modules_ast_locks_dom_contracts_and_trailing_newlines_hold(self):
        self.assertEqual(len(PROTECTED), 22)
        for rel, expected in PROTECTED.items():
            self.assertFalse(Path(rel).name.startswith("test_r"))
            self.assertEqual(r80.digest((ROOT / rel).read_bytes().replace(b"\r\n", b"\n")), expected, rel)
        for rel, count in (("web_form.py", 1), ("form_structure.py", 1), ("form_pages.py", 1),
                           ("analyzer.py", 7), ("notifier.py", 18), ("main.py", 1)):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, rel)
        for rel, count in (("web_form.py", 13), ("form_structure.py", 4)):
            src = (ROOT / rel).read_text(encoding="utf-8")
            nodes = {n.name: n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
            locks = r63.SCOPE_HASHES[rel]
            self.assertEqual(len(locks), count)
            for name, expected in locks.items():
                self.assertEqual(r63.digest(ast.get_source_segment(src, nodes[name]))[1], expected, name)
        self.assertEqual(form_pages.VISIBILITY_CONTRACTS, {
            "passenger-profile", "notification-email", "business-scenario", "transfer-details", "mixed-cabin",
        })
        page = self.get_page("/settings").get_data(as_text=True)
        self.assertEqual((page.count("<details"), page.count("data-form-section=")), (4, 6))
        source = form_pages.FORM_PAGE_TEMPLATE
        self.assertEqual(source.count("element.hidden ="), 6)
        for token in ("function syncBusinessTeamAdults(source)", "field('team_passenger_count')?.addEventListener",
                      "field('adult_count')?.addEventListener", "syncBusinessTeamAdults('initial')"):
            self.assertIn(token, source)
        for token in ("details.open =", "setAttribute('open'", "classList.toggle('open'",
                      "data-show-if", "data-advanced-depth"):
            self.assertNotIn(token, source)

    def test_g08_frozen_three_surfaces_eleven_form_baselines_and_normal_roundtrip_stay_exact(self):
        # Reuse the isolated R81 oracle: all three hashes, 11 x 2 normalized forms and the round trip.
        r81.PriceCopyGuards(
            "test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact"
        ).debug()
