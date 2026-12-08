"""Versioned catalog corrections with selective invalidation of open records.

A catalog correction is an immutable, numbered patch to one replica field of
the active source release (for example the installation work time of replica
``yi-copy`` from 180 to 120 seconds).  Staged source feeds stay immutable: the
effective catalog is the active publication overlaid with corrections in
revision order, so every revision keeps a before/after row that can be read
back later.

Submitting a correction scans the unfinished approvals (``review`` and
``approved`` handoffs).  Only a handoff whose saved option actually assigns
the corrected replica is marked as affected; other in-flight handoffs and
terminal vouchers are untouched.  Each affected approval then decides between
``hold`` (keep the resource claim and wait for re-review) and ``release``
(cancel the handoff so the replica and crate are free for a new arrangement).
Retrying the same correction identifier replays the stored record and never
allocates another revision or duplicate impact/decision rows.
"""
import json

from ..codec import encode
from ..errors import ServiceError
from . import feeds

# Catalog scalar fields that a correction may patch, with the same bounds the
# source-row normalizer enforces when the feed is staged.
CORRECTABLE_FIELDS = {
    "install_seconds": (30, 18000),
    "length_cm": (1, 200),
    "width_cm": (1, 200),
    "kg": (1, 200),
    "condition": (1, 5),
}

HOLD = "hold"
RELEASE = "release"
CHOICES = {
    "hold": HOLD,
    "keep": HOLD,
    "retain": HOLD,
    "continue": HOLD,
    "hold-for-review": HOLD,
    "hold_for_review": HOLD,
    "await-review": HOLD,
    "await_review": HOLD,
    "release": RELEASE,
    "cancel": RELEASE,
    "free": RELEASE,
    "dismiss": RELEASE,
    "reschedule": RELEASE,
}

_MISSING = object()


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_corrections (
            correction_id TEXT PRIMARY KEY,
            revision INTEGER NOT NULL UNIQUE,
            replica TEXT NOT NULL,
            field TEXT NOT NULL,
            old_value TEXT NOT NULL,
            new_value TEXT NOT NULL,
            before_row TEXT NOT NULL,
            after_row TEXT NOT NULL,
            request TEXT NOT NULL,
            actor TEXT NOT NULL,
            at INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_correction_impacts (
            correction_id TEXT NOT NULL REFERENCES catalog_corrections(correction_id),
            kind TEXT NOT NULL CHECK(kind IN ('handoff', 'plan')),
            record_id TEXT NOT NULL,
            state TEXT NOT NULL,
            references_field TEXT NOT NULL,
            detail TEXT NOT NULL,
            PRIMARY KEY(correction_id, kind, record_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_correction_decisions (
            correction_id TEXT NOT NULL REFERENCES catalog_corrections(correction_id),
            handoff TEXT NOT NULL REFERENCES work_handoffs(id),
            choice TEXT NOT NULL CHECK(choice IN ('hold', 'release')),
            actor TEXT NOT NULL,
            at INTEGER NOT NULL,
            note TEXT NOT NULL,
            transition_sequence INTEGER NOT NULL,
            PRIMARY KEY(correction_id, handoff)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS catalog_correction_impact_record
        ON catalog_correction_impacts(kind, record_id)
    """)


# ---------------------------------------------------------------------------
# Input helpers.  The public contract uses the canonical names below; the
# alias lists keep the entry usable when callers follow the older vocabulary
# (``subject``/``handoff_id``/...) used elsewhere in the service.
# ---------------------------------------------------------------------------

def pick(data, canonical, aliases=(), default=_MISSING):
    if canonical in data and data[canonical] is not None:
        return data[canonical]
    for name in aliases:
        if name in data and data[name] is not None:
            return data[name]
    if default is _MISSING:
        raise ValueError(f"Missing field {canonical}")
    return default


def token_value(value, name):
    return feeds.token(value, name)


def integer_value(value, name, minimum, maximum):
    return feeds.number(value, name, minimum, maximum)


def text_value(value, name, limit, default=""):
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    return feeds.text(value, name, limit)


def normalize_choice(value):
    if isinstance(value, bool):
        raise ValueError("decision must be 'hold' (keep the claim) or 'release' (free and reschedule)")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("decision must be 'hold' (keep the claim) or 'release' (free and reschedule)")
    normalized = value.strip().lower().replace("_", "-").replace(" ", "-")
    choice = CHOICES.get(normalized)
    if choice is None:
        for prefix in ("catalog-correction-", "correction-", "catalog-"):
            if normalized.startswith(prefix):
                choice = CHOICES.get(normalized[len(prefix):])
                if choice:
                    break
    if choice is None:
        raise ValueError("decision must be 'hold' (keep the claim) or 'release' (free and reschedule)")
    return choice


def parse_submit(data):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    correction_id = token_value(pick(data, "correction_id", ("correction", "id", "correction-no",
                                                           "correction_no")), "correction_id")
    replica = token_value(pick(data, "replica", ("replica_id", "subject", "item", "item_id",
                                                 "catalog_id", "replica_ref", "catalog_item")), "replica")
    field = pick(data, "field", ("catalog_field", "attribute", "key", "column"), default="install_seconds")
    if not isinstance(field, str) or field not in CORRECTABLE_FIELDS:
        raise ValueError(f"field must be one of {sorted(CORRECTABLE_FIELDS)}")
    minimum, maximum = CORRECTABLE_FIELDS[field]
    old_aliases = ("expected_old_value", "previous_value", "original_value", "recorded_value",
                   "old", "expected_value", f"old_{field}", f"{field}_old", f"old-{field}")
    new_aliases = ("corrected_value", "actual_value", "correction_value", "value", "new",
                   f"new_{field}", f"{field}_new", f"new-{field}", f"{field}_value")
    raw_old = pick(data, "old_value", old_aliases, default=None)
    raw_new = pick(data, "new_value", new_aliases, default=_MISSING)
    if raw_new is _MISSING:
        raise ValueError("Missing field new_value")
    new_value = integer_value(raw_new, "new_value", minimum, maximum)
    old_value = None
    if raw_old is not None:
        old_value = integer_value(raw_old, "old_value", minimum, maximum)
    actor = token_value(pick(data, "actor", ("operator", "submitted_by", "by", "operator_id",
                                             "reviewer", "reviewer_id", "user")), "actor")
    at = feeds.timestamp(pick(data, "at", ("submitted_at", "recorded_at", "timestamp",
                                           "corrected_at", "occurred_at")), "at")
    reason = text_value(pick(data, "reason", ("note", "comment", "description", "summary"), default=""),
                        "reason", 200)
    request = {"correction_id": correction_id, "replica": replica, "field": field,
               "old_value": old_value, "new_value": new_value, "actor": actor, "at": at,
               "reason": reason}
    return request


# ---------------------------------------------------------------------------
# Effective catalog = immutable active release + ordered correction patches.
# ---------------------------------------------------------------------------

def current_revision(db):
    return db.execute("SELECT COALESCE(MAX(revision), 0) FROM catalog_corrections").fetchone()[0]


def rows_at_revision(db, revision):
    active = feeds.active(db)
    rows = feeds.rows(db, active["feed"])
    patches = db.execute(
        "SELECT replica, field, new_value FROM catalog_corrections WHERE revision<=? ORDER BY revision",
        (revision,)).fetchall() if revision else []
    by_id = {row["id"]: dict(row) for row in rows}
    for patch in patches:
        row = by_id.get(patch["replica"])
        if row is None:
            # Targets always exist in the staged release; corrections never
            # delete catalog rows, so this is defensive only.
            continue
        row[patch["field"]] = json.loads(patch["new_value"])
        by_id[patch["replica"]] = row
    return [by_id[row["id"]] for row in rows]


def effective_rows(db):
    return rows_at_revision(db, current_revision(db))


def get(db, correction_id):
    row = db.execute("SELECT * FROM catalog_corrections WHERE correction_id=?", (correction_id,)).fetchone()
    if not row:
        raise ServiceError(404, "correction_unknown", "No catalog correction with this identifier")
    return row


def decision_map(db, correction_id):
    return {row["handoff"]: dict(row) for row in db.execute(
        "SELECT * FROM catalog_correction_decisions WHERE correction_id=?", (correction_id,))}


def impact_view(db, correction_id):
    rows = db.execute(
        "SELECT * FROM catalog_correction_impacts WHERE correction_id=? ORDER BY kind, record_id",
        (correction_id,)).fetchall()
    decisions = decision_map(db, correction_id)
    handoffs, plans = [], []
    for row in rows:
        item = {"kind": row["kind"], "record_id": row["record_id"], "state": row["state"],
                "references_field": row["references_field"], "detail": json.loads(row["detail"])}
        if row["kind"] == "handoff":
            decision = decisions.get(row["record_id"])
            item["handoff"] = row["record_id"]
            # The correction invalidates the old planning basis of exactly
            # these unfinished approvals until the hold/release decision lands.
            item["invalidated"] = True
            if decision:
                item["decision"] = decision["choice"]
                item["status"] = "held" if decision["choice"] == HOLD else "released"
                item["decision_actor"] = decision["actor"]
                item["decision_at"] = decision["at"]
            else:
                item["decision"] = None
                item["status"] = "awaiting_decision"
            current = db.execute("SELECT state, sequence FROM work_handoffs WHERE id=?",
                                 (row["record_id"],)).fetchone()
            if current:
                item["current_state"] = current["state"]
                item["sequence"] = current["sequence"]
            handoffs.append(item)
        else:
            plans.append(item)
    unaffected = [row["id"] for row in db.execute("""
        SELECT h.id FROM work_handoffs h
        WHERE h.state IN ('review','approved')
          AND NOT EXISTS (SELECT 1 FROM catalog_correction_impacts i
                          WHERE i.correction_id=? AND i.kind='handoff' AND i.record_id=h.id)
        ORDER BY h.touched_at, h.id
    """, (correction_id,))]
    terminal = [row["id"] for row in db.execute(
        "SELECT id FROM work_handoffs WHERE state IN ('completed','cancelled','declined') ORDER BY touched_at, id")]
    return {"handoffs": handoffs, "plans": [item["record_id"] for item in plans],
            "unaffected_handoffs": unaffected, "terminal_handoffs": terminal}


def present(db, row):
    impacts = impact_view(db, row["correction_id"])
    return {
        "correction_id": row["correction_id"],
        "revision": row["revision"],
        "version": row["revision"],
        "catalog_version": row["revision"],
        "replica": row["replica"],
        "field": row["field"],
        "old_value": json.loads(row["old_value"]),
        "new_value": json.loads(row["new_value"]),
        "before": json.loads(row["before_row"]),
        "after": json.loads(row["after_row"]),
        "actor": row["actor"],
        "at": row["at"],
        "reason": row["reason"],
        "impacts": impacts,
        "affected": impacts["handoffs"],
        "affected_handoffs": [item["handoff"] for item in impacts["handoffs"]],
        "invalidated_handoffs": [item["handoff"] for item in impacts["handoffs"]
                                 if item.get("invalidated")],
    }


# ---------------------------------------------------------------------------
# Submit: immutable versioned correction + selective impact invalidation.
# ---------------------------------------------------------------------------

def _option_assigns_replica(option, replica):
    assignment = option.get("evidence", {}).get("station_assignment", {})
    if replica in assignment.values():
        return True
    return any(claim.get("subject") == replica for claim in option.get("claims", []))


def scan_impacts(db, row):
    """Record exactly the unfinished records that used the corrected replica."""
    cid = row["correction_id"]
    replica = row["replica"]
    field = row["field"]

    # Lazy imports keep the module graph acyclic (planning reads effective
    # catalog rows through this module).
    from . import planning

    handoff_rows = db.execute("""
        SELECT h.id AS handoff, h.plan_id, h.option_id, h.state, h.sequence
        FROM work_handoffs h WHERE h.state IN ('review', 'approved')
        ORDER BY h.touched_at, h.id
    """).fetchall()
    affected = []
    for handoff in handoff_rows:
        plan = planning.get(db, handoff["plan_id"])
        option = planning.selected(plan, handoff["option_id"])
        if not _option_assigns_replica(option, replica):
            continue
        detail = {"plan_id": handoff["plan_id"], "option_id": handoff["option_id"],
                  "assignment": option.get("evidence", {}).get("station_assignment", {}),
                  "evidence": option.get("evidence"), "claims": option.get("claims")}
        db.execute("""
            INSERT INTO catalog_correction_impacts
                (correction_id, kind, record_id, state, references_field, detail)
            VALUES (?, 'handoff', ?, ?, ?, ?)
        """, (cid, handoff["handoff"], handoff["state"], field, encode(detail)))
        affected.append(handoff["handoff"])

    for plan in db.execute("SELECT plan_id, options FROM business_plans ORDER BY rowid"):
        options = json.loads(plan["options"])
        if not any(_option_assigns_replica(option, replica) for option in options):
            continue
        db.execute("""
            INSERT INTO catalog_correction_impacts
                (correction_id, kind, record_id, state, references_field, detail)
            VALUES (?, 'plan', ?, 'saved', ?, ?)
            ON CONFLICT(correction_id, kind, record_id) DO NOTHING
        """, (cid, plan["plan_id"], field, encode({"options": [o["id"] for o in options]})))
    return affected


def submit(db, data):
    request = parse_submit(data)
    cid = request["correction_id"]
    previous = db.execute("SELECT * FROM catalog_corrections WHERE correction_id=?", (cid,)).fetchone()
    if previous is not None:
        if json.loads(previous["request"]) != request:
            raise ServiceError(409, "correction_conflict",
                               "Correction identifier already names different correction data")
        # Same correction retried: return the original version and outcome.
        return present(db, previous)

    active = feeds.active(db)
    current_rows = effective_rows(db)
    target = next((row for row in current_rows if row["id"] == request["replica"]), None)
    if target is None:
        raise ServiceError(404, "catalog_replica_unknown",
                           f"Catalog has no replica {request['replica']} in release {active['version']}")
    old_current = target[request["field"]]
    if request["old_value"] is not None and request["old_value"] != old_current:
        raise ServiceError(409, "correction_base_moved",
                           f"Recorded old value {request['old_value']} no longer matches the current "
                           f"catalog value {old_current} for {request['replica']}.{request['field']}")
    if request["new_value"] == old_current:
        raise ValueError("Corrected value must differ from the current catalog value")

    before_row = dict(target)
    after_row = dict(target)
    after_row[request["field"]] = request["new_value"]
    # Re-run the source normalizer so a correction can never bypass catalog
    # shape/range invariants (types, dimensions, routes, crate separation).
    from . import tactile_logistics as rules
    after_row = rules.normalize(after_row)
    before_row = rules.normalize(before_row)

    revision = current_revision(db) + 1
    db.execute("""
        INSERT INTO catalog_corrections
            (correction_id, revision, replica, field, old_value, new_value,
             before_row, after_row, request, actor, at, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (cid, revision, request["replica"], request["field"],
          encode(old_current), encode(request["new_value"]),
          encode(before_row), encode(after_row), encode(request),
          request["actor"], request["at"], request["reason"]))
    row = get(db, cid)
    scan_impacts(db, row)
    return present(db, row)


# ---------------------------------------------------------------------------
# Read-only version history and catalog read-back.
# ---------------------------------------------------------------------------

def history(db, data):
    feeds.fields(data, (), ("limit",))
    limit = feeds.number(data.get("limit", 25), "limit", 1, 100)
    rows = db.execute(
        "SELECT * FROM catalog_corrections ORDER BY revision DESC LIMIT ?", (limit,)).fetchall()
    return {"catalog_version": current_revision(db),
            "corrections": [present(db, row) for row in rows]}


def detail(db, data):
    cid = pick(data, "correction_id", ("correction", "id"))
    if not isinstance(cid, str):
        raise ValueError("Missing field correction_id")
    return present(db, get(db, feeds.token(cid, "correction_id")))


def inspect_catalog(db, data):
    feeds.fields(data, (), ("revision", "correction_id"))
    revision = data.get("revision")
    if revision is not None:
        revision = feeds.number(revision, "revision", 1, 2**62)
    elif "correction_id" in data:
        revision = get(db, feeds.token(data["correction_id"], "correction_id"))["revision"]
    else:
        revision = current_revision(db)
    active = feeds.active(db)
    rows = rows_at_revision(db, revision)
    return {"catalog_version": revision, "feed_version": active["version"], "feed": active["feed"],
            "rows": rows}


# ---------------------------------------------------------------------------
# Affected approval decision: hold the claim for re-review or release it.
# ---------------------------------------------------------------------------

def resolve(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    cid = token_value(pick(data, "correction_id", ("correction", "id", "correction-no")), "correction_id")
    handoff_id = token_value(
        pick(data, "handoff", ("handoff_id", "loan", "loan_id", "approval", "approval_id",
                              "review_id")),
        "handoff")
    choice_raw = pick(data, "decision", ("choice", "verdict", "resolution", "action"), default=_MISSING)
    if choice_raw is _MISSING:
        # Convenience contract: {"release": true} / {"hold": true}.
        if data.get("release") is True or data.get("release_decision") is True:
            choice_raw = RELEASE
        elif data.get("hold") is True or data.get("hold_for_review") is True:
            choice_raw = HOLD
        else:
            raise ValueError("Missing field decision: use 'hold' or 'release'")
    choice = normalize_choice(choice_raw)
    actor = token_value(pick(data, "actor", ("operator", "reviewer", "by", "operator_id", "reviewer_id",
                                             "user")), "actor")
    at = feeds.timestamp(pick(data, "at", ("decided_at", "timestamp", "at_time", "decision_at",
                                           "resolved_at")), "at")
    note = text_value(pick(data, "note", ("comment", "reason", "decision_note"), default=""), "note", 200)
    sequence = data.get("expected_sequence", data.get("sequence"))
    expected_sequence = feeds.number(sequence, "expected_sequence", 1, 2**62) if sequence is not None else None
    readback_plan = data.get("readback_plan_id", data.get("plan_id", data.get("proposal_id")))

    correction = get(db, cid)
    from . import handoffs
    handoff = handoffs.get(db, handoff_id)
    impact = db.execute(
        "SELECT 1 FROM catalog_correction_impacts WHERE correction_id=? AND kind='handoff' AND record_id=?",
        (cid, handoff_id)).fetchone()
    if impact is None:
        raise ServiceError(409, "correction_not_affected",
                           f"Handoff {handoff_id} does not reference corrected replica "
                           f"{correction['replica']}")

    existing = db.execute(
        "SELECT * FROM catalog_correction_decisions WHERE correction_id=? AND handoff=?",
        (cid, handoff_id)).fetchone()
    effective_note = note or f"目录更正 {cid}：{'继续占住乙件等待复核' if choice == HOLD else '释放乙件后重新安排'}"
    if existing is not None:
        if (existing["choice"], existing["actor"], existing["at"], existing["note"]) != (
                choice, actor, at, effective_note):
            raise ServiceError(409, "correction_decision_conflict",
                               "This correction already records a different decision for the approval")
        return decision_response(db, correction, handoff_id, choice, existing, readback_plan, at)

    if handoff["state"] not in ("review", "approved"):
        raise ServiceError(409, "correction_decision_unavailable",
                           f"Handoff {handoff_id} is already {handoff['state']}; its voucher stays as recorded")

    # Route through the same transition machinery so sequence guards, clock
    # checks and the full handoff trajectory stay consistent.  'hold' is a
    # same-state transition that keeps work_claims in force; 'release' is a
    # cancellation, after which occupied() no longer counts the claims.
    transition_action = HOLD if choice == HOLD else "cancel"
    transition_data = {"handoff": handoff_id,
                       "expected_sequence": expected_sequence if expected_sequence is not None
                       else handoff["sequence"],
                       "action": transition_action, "actor": actor, "at": at, "note": effective_note}
    from . import tactile_logistics as rules
    transitioned = handoffs.transition(db, transition_data, rules)

    db.execute("""
        INSERT INTO catalog_correction_decisions
            (correction_id, handoff, choice, actor, at, note, transition_sequence)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (cid, handoff_id, choice, actor, at, effective_note, transitioned["sequence"]))
    decision = db.execute(
        "SELECT * FROM catalog_correction_decisions WHERE correction_id=? AND handoff=?",
        (cid, handoff_id)).fetchone()
    return decision_response(db, correction, handoff_id, choice, decision, readback_plan, at)


def decision_response(db, correction, handoff_id, choice, decision, readback_plan, known_at):
    from . import handoffs
    current = handoffs.get(db, handoff_id)
    shown = handoffs.present(db, current)
    claims = [dict(row) for row in db.execute(
        "SELECT subject, start_at, end_at FROM work_claims WHERE handoff=? ORDER BY subject, start_at",
        (handoff_id,)).fetchall()]
    result = {
        "correction_id": correction["correction_id"],
        "revision": correction["revision"],
        "catalog_version": correction["revision"],
        "handoff": shown,
        "handoff_id": handoff_id,
        "decision": choice,
        "choice": choice,
        "outcome": "held_for_review" if choice == HOLD else "released_for_reschedule",
        "status": "held" if choice == HOLD else "released",
        "actor": decision["actor"],
        "at": decision["at"],
        "note": decision["note"],
        "transition_sequence": decision["transition_sequence"],
        "claims": claims,
    }
    if readback_plan:
        result["readback"] = readback(db, {"plan_id": readback_plan,
                                           "correction_id": correction["correction_id"],
                                           "known_at": known_at})
    return result


# ---------------------------------------------------------------------------
# Read-back: re-evaluate a saved two-station request against current catalog
# and current resource occupancy to see whether the shipment recovers.
# ---------------------------------------------------------------------------

def readback(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    plan_id = token_value(pick(data, "plan_id", ("proposal_id", "plan")), "plan_id")
    cid = pick(data, "correction_id", ("correction", "id"), default=None)
    correction = get(db, feeds.token(cid, "correction_id")) if cid else None
    known_raw = pick(data, "known_at", ("at", "as_of"), default=None)
    known_at = feeds.timestamp(known_raw, "known_at") if known_raw is not None else None

    from . import handoffs, planning, tactile_logistics as rules
    plan = planning.get(db, plan_id)
    if known_at is None:
        known_at = plan["known_at"]
    query = json.loads(plan["request"])
    busy = handoffs.occupied(db, plan["start_at"], plan["end_at"])
    active, options, omissions = planning.evaluate(
        db, rules, query, known_at, plan["start_at"], plan["end_at"], busy)
    target = correction["replica"] if correction else None
    matched = [option["id"] for option in options
               if target and _option_assigns_replica(option, target)]
    return {
        "plan_id": plan_id,
        "correction_id": correction["correction_id"] if correction else None,
        "revision": correction["revision"] if correction else current_revision(db),
        "catalog_version": current_revision(db),
        "known_at": known_at,
        "start_at": plan["start_at"],
        "end_at": plan["end_at"],
        "feed_version": active["version"],
        "status": "recommendations" if options else "no_match",
        "options": options,
        "omissions": omissions,
        "target_replica": target,
        "recovered": bool(matched) if target else bool(options),
        "matched_option": matched[0] if matched else None,
        "booked": busy,
    }
