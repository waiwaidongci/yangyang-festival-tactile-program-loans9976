"""Bind the online feed, facts, planning and review operations."""
from . import catalog_corrections, feeds, handoffs, operations, planning
from . import tactile_logistics as rules


def configure(db):
    feeds.configure(db)
    operations.configure(db)
    planning.configure(db)
    handoffs.configure(db)
    catalog_corrections.configure(db)


def stage(db, data):
    return feeds.stage(db, data, rules.normalize)


def submit(db, data):
    return operations.submit(db, data, rules.fact)


def recommend(db, data):
    return planning.make(db, data, rules, handoffs.occupied)


def recheck(db, data):
    return planning.compare(db, data, rules, handoffs.occupied)


def transition(db, data):
    return handoffs.transition(db, data, rules)


ACTIONS = {
    "stage-tactile-replicas": stage,
    "publish-tactile-inventory": feeds.publish,
    "record-replica-condition": submit,
    "recommend-tactile-cargo": recommend,
    "open-tactile-loan": handoffs.open_review,
    "review-tactile-loan": transition,
    "inspect-proposal": planning.inspect,
    "recheck-proposal": recheck,
    "list-proposals": planning.review_queue,
    "inspect-handoff": handoffs.detail,
    "list-pending-handoffs": handoffs.inbox,
    "inspect-claimed-slots": handoffs.conflicts,
    "feed-publications": feeds.history,
    "fact-history": operations.timeline,
    "facts-at": operations.by_subject,
    "feed-fact-changes": operations.changes,
    "compare-live-facts": operations.reconcile,
    "correct-tactile-catalog": catalog_corrections.submit,
    "catalog-corrections": catalog_corrections.history,
    "inspect-catalog-correction": catalog_corrections.detail,
    "inspect-tactile-catalog": catalog_corrections.inspect_catalog,
    "resolve-catalog-correction": catalog_corrections.resolve,
    "readback-catalog-recovery": catalog_corrections.readback,
    # Compatibility aliases for the same catalog-correction entry points.
    "record-catalog-correction": catalog_corrections.submit,
    "catalog-correction-history": catalog_corrections.history,
    "get-catalog-correction": catalog_corrections.detail,
    "decide-catalog-correction": catalog_corrections.resolve,
    "review-catalog-correction": catalog_corrections.resolve,
    "recheck-catalog-correction": catalog_corrections.readback,
    **rules.ACTIONS,
}

REPLAY_ACTIONS = set()
