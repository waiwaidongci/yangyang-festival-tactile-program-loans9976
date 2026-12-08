"""Catalog correction entry module (canonical implementation: catalog_corrections).

This module is a stable import alias for callers/tests that refer to the
catalog correction feature as ``service.domain.catalog``.
"""
from .catalog_corrections import (  # noqa: F401
    CHOICES,
    CORRECTABLE_FIELDS,
    HOLD,
    RELEASE,
    configure,
    current_revision,
    decision_map,
    decision_response,
    detail,
    effective_rows,
    get,
    history,
    impact_view,
    inspect_catalog,
    normalize_choice,
    parse_submit,
    pick,
    present,
    readback,
    resolve,
    rows_at_revision,
    scan_impacts,
    submit,
    text_value,
    token_value,
)
