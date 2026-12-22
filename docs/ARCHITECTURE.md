# Contractline architecture

Contractline is a dependency-free Python implementation of the three
mechanisms that make data contracts real: a schema registry that
refuses breaking changes, quality gates that check the data itself,
and lineage that answers "who breaks if I change this?".

## Components

| Module | Responsibility |
|---|---|
| `src/contractline/schema.py` | Field/schema model, fingerprints, reader/writer compatibility rules |
| `src/contractline/registry.py` | Versioned subjects, compatibility enforcement, transitive checks, dry-run CI gate |
| `src/contractline/checks.py` | Freshness, volume, conformance, null-rate, uniqueness, distribution checks |
| `src/contractline/lineage.py` | Lineage DAG, cycle rejection, field-level impact propagation |

## Compatibility model

All four modes reduce to one predicate, `can_read(reader, writer)`,
which walks the reader's fields and reports resolution failures with
stable rule codes:

- `MISSING_FIELD_NO_DEFAULT` — reader requires a field the writer
  does not provide and no default/nullability covers it.
- `TYPE_NARROWING` / `INCOMPATIBLE_TYPE` — writer type does not
  promote to reader type (numeric lattice int < long < float <
  double, plus date → timestamp).
- `NULLABILITY_TIGHTENED` — writer may emit null, reader requires a
  value.
- `ENUM_VALUE_REMOVED` — writer may emit enum values the reader does
  not know.

BACKWARD is `can_read(new, old)`, FORWARD is `can_read(old, new)`,
FULL is both, NONE reports without enforcing. Because the modes are
directions of one predicate, the rules cannot drift apart — the
classic bug where "backward" and "forward" checks disagree about the
same change is structurally impossible.

Field renames resolve through `aliases`: a reader field matches a
writer field by name or by any declared previous name.

## Registry

Registration is the enforcement point. A subject has a compatibility
mode and an optional transitive flag; registering a schema checks it
against the latest version (or every prior version, transitively) and
raises `IncompatibleSchemaError` with the full report instead of
writing a breaking version. Re-registering an identical schema is
idempotent via content fingerprint, so producer restarts are safe.
`check()` is the dry-run form intended for CI on schema pull requests.

## Quality gates

`QualityGate.evaluate(rows, baseline_rows=..., now=...)` returns a
`GateReport` of pass/warn/fail results, each carrying the observed
value next to its threshold:

- **Volume** — minimum rows, and percentage change vs baseline.
- **Freshness** — age of the newest record vs SLA (warn at 2× SLA).
- **Schema conformance** — per-value type checks against the contract,
  including enum membership; undeclared fields warn.
- **Null rates** — per non-nullable field.
- **Uniqueness** — duplicate counts for declared key fields.
- **Distribution** — numeric mean shift in pooled standard deviations;
  categorical total variation distance. High-cardinality fields (IDs)
  are excluded: their TVD is ~1.0 between any two batches by
  construction, so checking them would be noise.

Warn thresholds sit at half the fail threshold throughout, so drift is
visible before it becomes an outage.

## Lineage and impact

Edges optionally carry a column mapping (`{"amount": "line_total"}`).
`downstream_impact(dataset, changed_fields)` propagates affected
fields through mappings with a worklist algorithm, revisiting a
dataset when new fields reach it — which handles diamond graphs where
two paths affect different fields of the same dataset. Datasets
reachable only through unmapped columns are excluded, so a
`status`-only change does not page the finance dashboard team. Cycles
are rejected at insert time; `topological_order()` gives a valid
build order.

## Invariants the tests pin

- The full compatibility matrix: every change type × both directions,
  with rule codes asserted, not just booleans.
- The transitive trap: v3 compatible with v2 but not v1 is rejected
  under transitive checking and accepted without it.
- Impact results equal a brute-force transitive-closure oracle over
  randomized DAGs (seeded property test).
- Each quality check fails on a batch degraded in exactly its
  dimension, and a clean batch passes all of them.

## What this is not

No persistence, no HTTP API, no Avro/Protobuf wire format, no nested
record types. The README maps each component to its production
counterpart (Confluent Schema Registry, Great Expectations / Soda,
OpenLineage / DataHub) and states where the simplification bites.
