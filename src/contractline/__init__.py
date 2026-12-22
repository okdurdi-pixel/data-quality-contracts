"""Contractline: data contracts, quality gates, and lineage (stdlib only)."""

from .checks import (
    CheckResult,
    GateReport,
    QualityGate,
    QualityThresholds,
    Status,
)
from .lineage import CycleError, Impact, LineageGraph
from .registry import IncompatibleSchemaError, RegisteredSchema, SchemaRegistry
from .schema import (
    CompatibilityMode,
    CompatibilityReport,
    Field,
    Issue,
    Schema,
    check_compatibility,
)

__all__ = [
    "CheckResult",
    "CompatibilityMode",
    "CompatibilityReport",
    "CycleError",
    "Field",
    "GateReport",
    "Impact",
    "IncompatibleSchemaError",
    "Issue",
    "LineageGraph",
    "QualityGate",
    "QualityThresholds",
    "RegisteredSchema",
    "Schema",
    "SchemaRegistry",
    "Status",
    "check_compatibility",
]

__version__ = "0.1.0"
