"""Catalog correction entry: versioned before/after revisions, selective
invalidation of records referencing the old installation time, the hold vs
release decision on the affected approval, read-back of two-station recovery,
preservation of completed vouchers and retry idempotency."""
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain import tactile_logistics as rules
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError
from service.http_api import ApiServer

ROOT = Path(__file__).resolve().parents[1]

# Clock anchors shared with the operational narrative.
T0 = 1796680600          # start of the current service window
T_END = 1796708800
K0 = 1796680000          # planning known_at
CORR_AT = 1796680100
DECIDE_AT = 1796680200
OLD_SECONDS = 180
NEW_SECONDS = 120

RELIEF_STATION = {"station": "cabinet", "touch_type": "relief", "surface_cm": 60}
FIBER_STATION = {"station": "textures", "touch_type": "fiber", "surface_cm": 60}
TWO_STATIONS = [RELIEF_STATION, FIBER_STATION]


def catalog_rows(yi_seconds=OLD_SECONDS):
    return [
        {"id": "yi-copy", "types": ["relief"], "length_cm": 32, "width_cm": 22, "kg": 8,
         "install_seconds": yi_seconds, "destinations": {"estuary": 300}, "condition": 4,
         "crate": "crate-yi"},
        {"id": "bing-grid", "types": ["fiber"], "length_cm": 32, "width_cm": 22, "kg": 8,
         "install_seconds": 120, "destinations": {"estuary": 300}, "condition": 4,
         "crate": "crate-bing"},
        {"id": "ding-panel", "types": ["relief"], "length_cm": 32, "width_cm": 22, "kg": 8,
         "install_seconds": 200, "destinations": {"estuary": 300}, "condition": 4,
         "crate": "crate-ding"},
        {"id": "wu-panel", "types": ["relief"], "length_cm": 32, "width_cm": 22, "kg": 8,
         "install_seconds": 300, "destinations": {"estuary": 300}, "condition": 4,
         "crate": "crate-wu"},
    ]


def correction_payload(**overrides):
    payload = {"correction_id": "yi-install-180-120", "replica": "yi-copy",
               "field": "install_seconds", "old_value": OLD_SECONDS, "new_value": NEW_SECONDS,
               "actor": "catalog-admin", "at": CORR_AT,
               "reason": "复测乙复制件安装工时实为120秒"}
    payload.update(overrides)
    return payload


class CorrectionWorkbench(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "corrections.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.rows = catalog_rows()

    def dispatch(self, name, **data):
        result, _replayed = self.app.dispatch(name, data)
        return result

    def stage_publish(self, rows=None, feed="catalog-feed"):
        staged = self.dispatch("stage-tactile-replicas", feed=feed, rows=rows or self.rows)
        self.assertEqual(staged["accepted"], len(rows or self.rows))
        published = self.dispatch("publish-tactile-inventory", feed=feed, expected_version=0,
                                  reason="发布含乙件旧工时的来源目录")
        self.assertEqual(published["version"], 1)
        return published

    def recommend(self, plan_id, stations, budget, open_at, known_at=K0,
                  start_at=T0, end_at=T_END):
        return self.dispatch("recommend-tactile-cargo", plan_id=plan_id, known_at=known_at,
                             start_at=start_at, end_at=end_at, stations=stations,
                             destination="estuary", truck_cm=65, load_kg=23,
                             install_seconds=budget, open_at=open_at)

    def approve_loan(self, handoff, plan_id, option_id, opened_at=K0 + 8, approved_at=K0 + 25,
                     opener="op-lin", reviewer="op-mira", note="复核批准资源承诺"):
        self.dispatch("open-tactile-loan", handoff=handoff, plan_id=plan_id, option_id=option_id,
                      actor=opener, at=opened_at)
        return self.dispatch("review-tactile-loan", handoff=handoff, expected_sequence=1,
                             action="approve", actor=reviewer, at=approved_at, note=note)

    def held_yi_approval(self):
        """The unfinished approval that exclusively holds 乙 for the window."""
        plan = self.recommend("hold-yi-plan", [RELIEF_STATION], 180, T0 + 480)
        self.assertEqual([o["id"] for o in plan["options"]], ["yi-copy"])
        approved = self.approve_loan("hold-yi", "hold-yi-plan", "yi-copy",
                                     opened_at=K0 + 8, approved_at=K0 + 25,
                                     note="乙件单站托运已批准，占用乙件与箱")
        self.assertEqual((approved["state"], approved["sequence"]), ("approved", 2))
        return approved

    def completed_yi_voucher(self):
        """A finished voucher from an earlier, non-overlapping window."""
        start = 1795900000
        plan = self.recommend("done-yi-plan", [RELIEF_STATION], 180, start + 480,
                              known_at=start - 1000, start_at=start, end_at=start + 86400)
        self.assertEqual([o["id"] for o in plan["options"]], ["yi-copy"])
        self.dispatch("open-tactile-loan", handoff="done-yi-voucher", plan_id="done-yi-plan",
                       option_id="yi-copy", actor="op-archiv", at=start - 500)
        self.dispatch("review-tactile-loan", handoff="done-yi-voucher", expected_sequence=1,
                      action="approve", actor="op-mira", at=start - 400, note="历史批准凭证")
        completed = self.dispatch("review-tactile-loan", handoff="done-yi-voucher",
                                  expected_sequence=2, action="complete", actor="op-mira",
                                  at=start + 86400, note="交接完结，保留实际使用记录")
        self.assertEqual(completed["state"], "completed")
        return self.dispatch("inspect-handoff", handoff="done-yi-voucher")


class CorrectionScenarioTests(CorrectionWorkbench):
    def test_old_work_time_alone_makes_two_station_set_unfit(self):
        request = rules.query({"stations": TWO_STATIONS, "destination": "estuary",
                               "truck_cm": 65, "load_kg": 23, "install_seconds": 240,
                               "open_at": T0 + 540})
        old_rows = [rules.normalize(row) for row in catalog_rows()[:2]]
        self.assertEqual(rules.arrange(old_rows, request, T0), [])
        corrected = [rules.normalize({**catalog_rows()[0], "install_seconds": NEW_SECONDS}),
                     rules.normalize(catalog_rows()[1])]
        matches = rules.arrange(corrected, request, T0)
        self.assertEqual(len(matches), 1)
        self.assertEqual({station: row["id"] for station, row in matches[0][1].items()},
                         {"cabinet": "yi-copy", "textures": "bing-grid"})
        self.assertEqual(matches[0][2], 240)  # 120 + 120 combined installation

    def test_correction_versions_before_and_after_and_retries_are_idempotent(self):
        self.stage_publish()
        first = self.dispatch("correct-tactile-catalog", **correction_payload())
        self.assertEqual(first["revision"], 1)
        self.assertEqual(first["version"], 1)
        self.assertEqual(first["catalog_version"], 1)
        self.assertEqual(first["old_value"], OLD_SECONDS)
        self.assertEqual(first["new_value"], NEW_SECONDS)
        self.assertEqual(first["before"]["id"], "yi-copy")
        self.assertEqual(first["before"]["install_seconds"], OLD_SECONDS)
        self.assertEqual(first["after"]["install_seconds"], NEW_SECONDS)
        self.assertEqual(first["after"]["id"], "yi-copy")

        # The same correction retried verbatim returns the same version/body.
        retry = self.dispatch("correct-tactile-catalog", **correction_payload())
        self.assertEqual(retry, first)
        history = self.dispatch("catalog-corrections")
        self.assertEqual([item["revision"] for item in history["corrections"]], [1])
        self.assertEqual(history["catalog_version"], 1)

        detail = self.dispatch("inspect-catalog-correction", correction_id="yi-install-180-120")
        self.assertEqual(detail["before"]["install_seconds"], 180)
        self.assertEqual(detail["after"]["install_seconds"], 120)

        catalog_view = self.dispatch("inspect-tactile-catalog")
        yi = next(row for row in catalog_view["rows"] if row["id"] == "yi-copy")
        self.assertEqual(yi["install_seconds"], 120)

        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_corrections").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT revision FROM catalog_corrections").fetchone()[0], 1)

    def test_retrying_same_id_with_different_data_conflicts(self):
        self.stage_publish()
        self.dispatch("correct-tactile-catalog", **correction_payload())
        with self.assertRaises(ServiceError) as failure:
            self.dispatch("correct-tactile-catalog",
                          **correction_payload(new_value=110, reason="不同的更正内容"))
        self.assertEqual(failure.exception.status, 409)
        self.assertEqual(failure.exception.code, "correction_conflict")
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_corrections").fetchone()[0], 1)

    def test_stale_old_value_and_bad_new_value_are_rejected_without_version(self):
        self.stage_publish()
        with self.assertRaises(ServiceError) as stale:
            self.dispatch("correct-tactile-catalog", **correction_payload(old_value=999))
        self.assertEqual(stale.exception.code, "correction_base_moved")
        with self.assertRaises(ServiceError) as bad:
            self.dispatch("correct-tactile-catalog", **correction_payload(
                correction_id="bad-value", new_value=0))
        self.assertEqual(bad.exception.status, 422)
        with self.assertRaises(ServiceError) as missing_feed:
            fresh = Application(Path(self.directory.name) / "empty.sqlite3", configure, ACTIONS,
                                REPLAY_ACTIONS)
            fresh.dispatch("correct-tactile-catalog", correction_payload())
        self.assertEqual(missing_feed.exception.code, "feed_unavailable")
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_corrections").fetchone()[0], 0)

    def test_unknown_replica_is_404(self):
        self.stage_publish()
        with self.assertRaises(ServiceError) as failure:
            self.dispatch("correct-tactile-catalog",
                          **correction_payload(replica="ghost-copy"))
        self.assertEqual(failure.exception.status, 404)
        self.assertEqual(failure.exception.code, "catalog_replica_unknown")

    def test_second_genuine_correction_allocates_next_version_with_chain(self):
        self.stage_publish()
        self.dispatch("correct-tactile-catalog", **correction_payload())
        second = self.dispatch("correct-tactile-catalog",
                               **correction_payload(correction_id="yi-install-120-110",
                                                    old_value=120, new_value=110, at=CORR_AT + 100,
                                                    reason="复核再次微调"))
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["before"]["install_seconds"], 120)
        self.assertEqual(second["after"]["install_seconds"], 110)
        history = self.dispatch("catalog-corrections")
        self.assertEqual([item["revision"] for item in history["corrections"]], [2, 1])
        current = self.dispatch("inspect-tactile-catalog")
        self.assertEqual(next(r for r in current["rows"] if r["id"] == "yi-copy")["install_seconds"], 110)
        at_rev1 = self.dispatch("inspect-tactile-catalog", revision=1)
        self.assertEqual(next(r for r in at_rev1["rows"] if r["id"] == "yi-copy")["install_seconds"], 120)
        # Retrying the second correction does not add a third version.
        retry = self.dispatch("correct-tactile-catalog",
                              **correction_payload(correction_id="yi-install-120-110",
                                                   old_value=120, new_value=110, at=CORR_AT + 100,
                                                   reason="复核再次微调"))
        self.assertEqual(retry["revision"], 2)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_corrections").fetchone()[0], 2)

    def test_release_decision_invalidates_only_yi_approval_and_restores_two_station_match(self):
        self.stage_publish()
        self.held_yi_approval()                       # unfinished approval exclusively holds 乙
        # An unrelated approved in-flight record on 丁.
        ding_plan = self.recommend("hold-ding-plan", [RELIEF_STATION], 200, T0 + 500)
        self.assertEqual([o["id"] for o in ding_plan["options"]], ["ding-panel"])
        self.approve_loan("hold-ding", "hold-ding-plan", "ding-panel",
                          opened_at=K0 + 9, approved_at=K0 + 26, note="丁件在途批准")
        # An unrelated pending review on 戊 (install 300, cannot substitute in
        # the tight two-station budget either before or after correction).
        wu_plan = self.recommend("wu-review-plan", [RELIEF_STATION], 300, T0 + 600)
        self.assertEqual([o["id"] for o in wu_plan["options"]], ["wu-panel"])
        self.dispatch("open-tactile-loan", handoff="wu-review", plan_id="wu-review-plan",
                       option_id="wu-panel", actor="op-lin", at=K0 + 31)
        # A completed voucher for 乙 in an earlier window must stay frozen.
        voucher_before = self.completed_yi_voucher()

        # The same-window two-station request is a no-match under the old 180s.
        old_two = self.recommend("two-station-old", TWO_STATIONS, 240, T0 + 540, known_at=K0 + 40)
        self.assertEqual(old_two["status"], "no_match")
        self.assertIn("load-plan", old_two["omissions"])

        correction = self.dispatch("correct-tactile-catalog", **correction_payload())
        affected = {item["handoff"]: item for item in correction["affected"]}
        self.assertEqual(set(affected), {"hold-yi"})
        self.assertEqual(correction["invalidated_handoffs"], ["hold-yi"])
        self.assertTrue(affected["hold-yi"]["invalidated"])
        self.assertEqual(affected["hold-yi"]["status"], "awaiting_decision")
        self.assertEqual(affected["hold-yi"]["state"], "approved")
        self.assertEqual(affected["hold-yi"]["detail"]["assignment"],
                         {"cabinet": "yi-copy"})
        self.assertIn("hold-ding", correction["impacts"]["unaffected_handoffs"])
        self.assertIn("wu-review", correction["impacts"]["unaffected_handoffs"])
        self.assertIn("done-yi-voucher", correction["impacts"]["terminal_handoffs"])

        # Data source now carries 120s, but the claim still blocks the window.
        after_corr = self.recommend("two-station-after-correction", TWO_STATIONS, 240,
                                    T0 + 540, known_at=CORR_AT + 10)
        self.assertEqual(after_corr["status"], "no_match")
        self.assertEqual(after_corr["omissions"]["yi-copy"], "replica_or_crate_committed")

        # The unrelated pending approval still passes live re-check on the
        # corrected catalog (its own evidence is unchanged).
        wu_approved = self.dispatch("review-tactile-loan", handoff="wu-review",
                                     expected_sequence=1, action="approve", actor="op-mira",
                                     at=CORR_AT + 20, note="与乙工时更正无关，继续复核")
        self.assertEqual((wu_approved["state"], wu_approved["sequence"]), ("approved", 2))

        # The affected approval chooses release; the read-back proves the
        # two-station shipment recovers with 乙 at 120 seconds.
        decision = self.dispatch(
            "resolve-catalog-correction", correction_id="yi-install-180-120",
            handoff="hold-yi", decision="release", actor="op-mira", at=DECIDE_AT,
            expected_sequence=2, note="释放乙件，按120秒重新安排两站托运",
            readback_plan_id="two-station-old")
        self.assertEqual(decision["decision"], "release")
        self.assertEqual(decision["outcome"], "released_for_reschedule")
        self.assertEqual(decision["handoff"]["state"], "cancelled")
        self.assertEqual(decision["transition_sequence"], 3)
        readback = decision["readback"]
        self.assertEqual(readback["status"], "recommendations")
        self.assertTrue(readback["recovered"])
        self.assertEqual(readback["matched_option"], "yi-copy+bing-grid")
        self.assertEqual(readback["options"][0]["evidence"]["ready_at"], T0 + 540)

        # Retrying the decision returns the same result and writes no extra
        # transition or decision row.
        retry_decision = self.dispatch(
            "resolve-catalog-correction", correction_id="yi-install-180-120",
            handoff="hold-yi", decision="release", actor="op-mira", at=DECIDE_AT,
            expected_sequence=2, note="释放乙件，按120秒重新安排两站托运",
            readback_plan_id="two-station-old")
        self.assertEqual(retry_decision["handoff"]["state"], "cancelled")
        self.assertEqual(retry_decision["transition_sequence"], 3)
        self.assertEqual(retry_decision["readback"]["matched_option"], "yi-copy+bing-grid")

        # Rescheduling through the normal recommendation + loan flow works.
        rescheduled = self.recommend("two-station-rescheduled", TWO_STATIONS, 240, T0 + 540,
                                     known_at=DECIDE_AT + 10)
        self.assertEqual(rescheduled["status"], "recommendations")
        self.assertEqual([o["id"] for o in rescheduled["options"]], ["yi-copy+bing-grid"])
        new_loan = self.approve_loan("reschedule-yi", "two-station-rescheduled",
                                     "yi-copy+bing-grid", opened_at=DECIDE_AT + 11,
                                     approved_at=DECIDE_AT + 12,
                                     note="按更正后120秒工时批准两站托运")
        self.assertEqual(new_loan["state"], "approved")
        yi_slots = self.dispatch("inspect-claimed-slots", start_at=T0, end_at=T_END,
                                 subject="yi-copy")["claims"]
        self.assertTrue(any(claim["subject"] == "yi-copy" for claim in yi_slots))

        # Other in-flight record remains valid and occupied on 丁.
        ding_detail = self.dispatch("inspect-handoff", handoff="hold-ding")
        self.assertEqual(ding_detail["state"], "approved")
        self.assertEqual([e["action"] for e in ding_detail["history"]], ["open", "approve"])
        ding_slots = self.dispatch("inspect-claimed-slots", start_at=T0, end_at=T_END,
                                   subject="ding-panel")["claims"]
        self.assertTrue(ding_slots)

        # Completed voucher is byte-for-byte the original evidence and history.
        voucher_after = self.dispatch("inspect-handoff", handoff="done-yi-voucher")
        self.assertEqual(voucher_after["option"], voucher_before["option"])
        self.assertEqual(voucher_after["state"], "completed")
        self.assertEqual([e["action"] for e in voucher_after["history"]],
                         ["open", "approve", "complete"])
        # Frozen evidence still carries the old 180s combined installation.
        self.assertEqual(voucher_after["option"]["evidence"]["ready_at"]
                         - voucher_after["option"]["evidence"]["arrival_at"], 180)

        # A correction decision cannot touch the finished voucher.
        with self.assertRaises(ServiceError) as not_affected:
            self.dispatch("resolve-catalog-correction",
                          correction_id="yi-install-180-120", handoff="done-yi-voucher",
                          decision="release", actor="op-mira", at=DECIDE_AT + 20)
        self.assertEqual(not_affected.exception.code, "correction_not_affected")

        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_corrections").fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM catalog_correction_decisions").fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM catalog_correction_impacts WHERE kind='handoff'").fetchone()[0], 1)
            hold_history = [r["action"] for r in db.execute(
                "SELECT action FROM work_transitions WHERE handoff='hold-yi' ORDER BY sequence")]
            self.assertEqual(hold_history, ["open", "approve", "cancel"])
            # The completed voucher's claims and transitions are untouched.
            self.assertEqual(db.execute(
                "SELECT count(*) FROM work_transitions WHERE handoff='done-yi-voucher'").fetchone()[0], 3)

    def test_hold_decision_keeps_yi_occupied_and_readback_stays_blocked(self):
        self.stage_publish(rows=catalog_rows()[:2])  # only 乙(180) and 丙(120)
        self.held_yi_approval()
        old_two = self.recommend("two-station-old", TWO_STATIONS, 240, T0 + 540, known_at=K0 + 40)
        self.assertEqual(old_two["status"], "no_match")

        self.dispatch("correct-tactile-catalog", **correction_payload())
        decision = self.dispatch(
            "resolve-catalog-correction", correction_id="yi-install-180-120",
            handoff="hold-yi", decision="hold", actor="op-mira", at=DECIDE_AT,
            expected_sequence=2, note="继续占住乙件，等待复核结论")
        self.assertEqual(decision["decision"], "hold")
        self.assertEqual(decision["outcome"], "held_for_review")
        self.assertEqual(decision["handoff"]["state"], "approved")
        self.assertEqual(decision["transition_sequence"], 3)

        # The claim (replica + crate) is still in force.
        slots = self.dispatch("inspect-claimed-slots", start_at=T0, end_at=T_END)["claims"]
        yi_subjects = {c["subject"] for c in slots if c["subject"] in ("yi-copy", "crate-yi")}
        self.assertEqual(yi_subjects, {"yi-copy", "crate-yi"})
        yi_only = self.dispatch("inspect-claimed-slots", start_at=T0, end_at=T_END,
                                subject="yi-copy")["claims"]
        self.assertEqual({c["subject"] for c in yi_only}, {"yi-copy"})

        readback = self.dispatch("readback-catalog-recovery", plan_id="two-station-old",
                                 correction_id="yi-install-180-120", known_at=DECIDE_AT + 10)
        self.assertEqual(readback["status"], "no_match")
        self.assertFalse(readback["recovered"])
        self.assertEqual(readback["omissions"]["yi-copy"], "replica_or_crate_committed")

        # The hold decision is itself retry-idempotent.
        retry = self.dispatch(
            "decide-catalog-correction", correction_id="yi-install-180-120",
            handoff_id="hold-yi", choice="keep", reviewer="op-mira", at=DECIDE_AT,
            expected_sequence=3, note="继续占住乙件，等待复核结论")
        self.assertEqual(retry["transition_sequence"], 3)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM catalog_correction_decisions").fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM work_transitions WHERE handoff='hold-yi'").fetchone()[0], 3)

        # The ordinary review flow can still release a held approval.
        cancelled = self.dispatch("review-tactile-loan", handoff="hold-yi",
                                  expected_sequence=3, action="cancel", actor="op-mira",
                                  at=DECIDE_AT + 60, note="复核后改为释放并重新安排")
        self.assertEqual(cancelled["state"], "cancelled")
        slots_after = self.dispatch("inspect-claimed-slots", start_at=T0, end_at=T_END,
                                     subject="yi-copy")["claims"]
        self.assertEqual(slots_after, [])

    def test_generic_review_endpoint_also_accepts_hold_and_release_vocabulary(self):
        self.stage_publish(rows=catalog_rows()[:2])
        self.held_yi_approval()
        self.dispatch("correct-tactile-catalog", **correction_payload())
        # The standard review action understands 'release' as cancellation.
        released = self.dispatch("review-tactile-loan", handoff="hold-yi",
                                 expected_sequence=2, action="release", actor="op-mira",
                                 at=DECIDE_AT, note="经复核直接释放乙件")
        self.assertEqual(released["state"], "cancelled")
        slots = self.dispatch("inspect-claimed-slots", start_at=T0, end_at=T_END,
                              subject="yi-copy")["claims"]
        self.assertEqual(slots, [])

    def test_alias_entry_points_and_field_aliases(self):
        self.stage_publish(rows=catalog_rows()[:2])
        self.held_yi_approval()
        # Alias action name + alias field names for the correction entry.
        correction = self.dispatch(
            "record-catalog-correction", correction_id="alias-corr", replica_id="yi-copy",
            field="install_seconds", old=180, new=120, operator="catalog-admin",
            at=CORR_AT, comment="别名入口提交")
        self.assertEqual(correction["revision"], 1)
        # Alias decision action with handoff_id/choice/reviewer vocabulary.
        decision = self.dispatch(
            "decide-catalog-correction", correction_id="alias-corr", handoff_id="hold-yi",
            choice="release", reviewer="op-mira", at=DECIDE_AT, expected_sequence=2)
        self.assertEqual(decision["handoff"]["state"], "cancelled")
        history = self.dispatch("catalog-correction-history")
        self.assertEqual([c["correction_id"] for c in history["corrections"]], ["alias-corr"])
        one = self.dispatch("get-catalog-correction", correction_id="alias-corr")
        self.assertEqual(one["after"]["install_seconds"], 120)


class CorrectionHttpAndCliTests(unittest.TestCase):
    def test_http_entry_and_action_discovery(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "http-corr.sqlite3", configure, ACTIONS,
                          REPLAY_ACTIONS)
        server = ApiServer(("127.0.0.1", 0), app)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        address = server.server_address

        def request(method, path, body=None):
            conn = HTTPConnection(*address, timeout=3)
            self.addCleanup(conn.close)
            raw = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"} if raw is not None else {}
            conn.request(method, path, raw, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        status, body = request("POST", "/v1/actions/stage-tactile-replicas",
                               {"feed": "http-feed", "rows": catalog_rows()[:2]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["accepted"], 2)
        status, body = request("POST", "/v1/actions/publish-tactile-inventory",
                               {"feed": "http-feed", "expected_version": 0, "reason": "http"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["version"], 1)
        status, body = request("POST", "/v1/actions/correct-tactile-catalog",
                                correction_payload(correction_id="http-corr", actor="http-admin"))
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["revision"], 1)
        self.assertEqual(body["replayed"], False)

        status, listed_body = request("GET", "/v1/actions")
        self.assertEqual(status, 200)
        for name in ("correct-tactile-catalog", "catalog-corrections",
                     "inspect-catalog-correction", "resolve-catalog-correction",
                     "readback-catalog-recovery"):
            self.assertIn(name, listed_body["actions"])

    def test_cli_correction_subcommand_prints_version(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db_path = Path(directory.name) / "cli-corr.sqlite3"

        def cli(action, payload):
            return subprocess.run([sys.executable, "-m", "service", "--db", str(db_path),
                                   action, "--json", json.dumps(payload, ensure_ascii=False)],
                                  cwd=ROOT, check=False, capture_output=True, text=True, timeout=20)

        stage = cli("stage-tactile-replicas", {"feed": "cli-feed", "rows": catalog_rows()[:2]})
        self.assertEqual(stage.returncode, 0, stage.stderr)
        publish = cli("publish-tactile-inventory",
                      {"feed": "cli-feed", "expected_version": 0, "reason": "cli"})
        self.assertEqual(publish.returncode, 0, publish.stderr)
        corrected = cli("correct-tactile-catalog", correction_payload(
            correction_id="cli-corr", actor="cli-admin"))
        self.assertEqual(corrected.returncode, 0, corrected.stderr)
        envelope = json.loads(corrected.stdout)
        self.assertEqual(envelope["result"]["revision"], 1)
        self.assertEqual(envelope["result"]["after"]["install_seconds"], 120)
        # The help output advertises the new subcommand.
        help_proc = subprocess.run([sys.executable, "-m", "service", "--help"], cwd=ROOT,
                                   check=True, capture_output=True, text=True, timeout=20)
        self.assertIn("correct-tactile-catalog", help_proc.stdout)


class CorrectionFixtureScenarioTests(unittest.TestCase):
    def test_catalog_correction_fixture_plays_all_steps(self):
        from service.scenario import load_steps, play
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "fixture.sqlite3", configure, ACTIONS,
                          REPLAY_ACTIONS)
        steps = load_steps(ROOT / "fixtures" / "catalog-correction.json")
        result = play(app, steps)
        self.assertEqual(result["passed"], len(steps))
        self.assertEqual(len(steps), 28)
        with app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_corrections").fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT state FROM work_handoffs WHERE id='hold-yi'").fetchone()[0], "cancelled")


if __name__ == "__main__":
    unittest.main()
