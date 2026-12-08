"""Alias module for the catalog correction feature.

The canonical implementation lives in :mod:`service.domain.catalog_corrections`;
this re-export keeps ``service.domain.corrections`` importable for entry points
and regression tests written against that vocabulary.
"""
from .catalog_corrections import *  # noqa: F401,F403
from .catalog_corrections import (  # noqa: F401
    configure,
    submit,
    history,
    detail,
    inspect_catalog,
    resolve,
    readback,
    effective_rows,
    rows_at_revision,
    current_revision,
)
