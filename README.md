# Contractline

Data contracts and quality gates: a schema registry with
backward/forward/full compatibility enforcement, freshness / volume /
distribution quality checks, and field-level lineage impact analysis.

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Tests](https://img.shields.io/badge/tests-29%20unittest-2ea44f)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-lightgrey)
![License](https://img.shields.io/badge/license-MIT-blue)

## Why this exists

Data pipelines break in a specific, preventable way: a producer changes
a schema — adds a required field, narrows a type, removes an enum
value — and a consumer three hops downstream fails at 3 a.m. The
information needed to prevent it existed at publish time; nobody
checked. And even when the schema holds, the data can quietly rot:
stale by three days, half the usual volume, nulls where there were
none, a distribution that no longer resembles what downstream models
were calibrated on.

Contractline implements the three mechanisms that close that gap, in
dependency-free Python:

1. **A registry that refuses breaking schemas.** Registration runs the
   compatibility check and rejects the write with rule-coded reasons,
   instead of letting consumers discover the break.
2. **Quality gates on the data itself.** Freshness, volume,
   conformance, null rates, uniqueness, and distribution shift, each
   reporting observed vs threshold.
3. **Lineage impact analysis.** "Who breaks if `orders.amount`
   changes?" answered transitively, at field granularity, through
   column renames.

## Features

| Capability | What it does | Where |
|---|---|---|
| Compatibility engine | Backward / forward / full / none from one reader/writer predicate | `schema.py` |
| Rule-coded reports | `MISSING_FIELD_NO_DEFAULT`, `TYPE_NARROWING`, `ENUM_VALUE_REMOVED`, … | `schema.py` |
| Type promotions | Numeric widening lattice (int < long < float < double), date → timestamp | `schema.py` |
| Renames via aliases | Reader fields resolve writer fields by previous names | `schema.py` |
| Versioned registry | Per-subject modes, transitive checks, idempotent re-registration, CI dry-run | `registry.py` |
| Quality gates | Freshness, volume, conformance, null rate, uniqueness, distribution | `checks.py` |
| Distribution checks | Numeric mean shift (pooled std), categorical total variation distance | `checks.py` |
| Lineage DAG | Cycle rejection, topological order, field-level impact propagation | `lineage.py` |
| Fingerprints | Stable content hash; identical schemas de-duplicate | `schema.py` |

## Architecture

```mermaid
flowchart LR
    P[Producer] -->|register schema| R[Schema registry]
    R --> C[Compatibility check<br/>reader/writer resolution]
    C -->|compatible| V[(Versioned subjects)]
    C -->|breaking| X[Rejected with<br/>rule-coded report]
    P -->|publish batch| G[Quality gate]
    V --> G
    G -->|pass / warn / fail| D[Downstream consumers]
    L[Lineage graph<br/>column mappings] --> I[Impact analysis<br/>who breaks, which fields]
    R -.->|proposed change| I
```

### Registration flow

```mermaid
sequenceDiagram
    participant P as Producer
    participant R as Registry
    participant C as Compatibility
    P->>R: register("orders", v2 with required "region")
    R->>C: can_read(reader=v2, writer=v1)?  [backward mode]
    C-->>R: MISSING_FIELD_NO_DEFAULT on 'region'
    R-->>P: IncompatibleSchemaError (nothing written)
    P->>R: register("orders", v2 with defaulted "coupon")
    R->>C: can_read(reader=v2, writer=v1)?
    C-->>R: no issues
    R-->>P: registered as version 2
```

## Quickstart

No installs, no API keys. Python 3.11+ standard library only.

```bash
python3 demo.py                                  # end-to-end demo
python3 -m unittest discover -s tests -v         # full test suite (29 tests)
python3 benchmarks/bench.py                      # local benchmarks
```

Open `web/index.html` in a browser for the interactive product demo
(self-contained, no build step): schema diff viewer with breaking-change
verdicts per mode, lineage graph with impact highlighting, and a
quality-gate panel. The JS mirrors the Python rules.

### Library use

```python
import sys
sys.path.insert(0, "src")
from contractline import Field, Schema, SchemaRegistry, check_compatibility

v1 = Schema("orders", (
    Field("order_id", "string"),
    Field("amount", "int"),
    Field("note", "string", nullable=True),
))
registry = SchemaRegistry()
registry.configure("orders", "backward", transitive=True)
registry.register("orders", v1, owner="checkout-team")

# Dry-run in CI before merging a schema change:
report = registry.check("orders", Schema("orders", v1.fields + (
    Field("region", "string"),            # required, no default
)))
print(report.summary())                   # BREAKING under backward ...
```

## Demo output

Real output of `python3 demo.py` (synthetic data, fixed clock):

```text
registered orders v1 fingerprint=0cacfb70aea6489a

1) Producer tries to add a REQUIRED field 'region' (no default):
   rejected by the registry:
   BREAKING under backward (backward=breaking, forward=ok)
     change: field added: region (string, REQUIRED, no default)
     [backward] MISSING_FIELD_NO_DEFAULT on 'region': reader requires 'region' but writer does not provide it and no default is declared

2) Producer adds 'coupon' WITH a default, and widens amount int->long:
   COMPATIBLE under backward (backward=ok, forward=breaking)
     change: field amount: type int -> long
     change: field added: coupon (string, with default)
   registered orders v2 fingerprint=41e86951c87d02be

3) Quality gate on a degraded batch (stale, nulls, duplicates):
   quality gate: FAIL (4 failures, 0 warnings)
     [PASS] volume: observed=100 threshold=>= 1 rows
     [FAIL] freshness: observed=72.0 threshold=age <= 24h - data is stale
     [FAIL] schema_conformance: observed=20 threshold=0 violations - row 0: amount=None is not long; row 1: amount=None is not long; row 2: amount=None is not long
     [PASS] null_rate[order_id]: observed=0.0 threshold=<= 0.05
     [FAIL] null_rate[amount]: observed=0.2 threshold=<= 0.05
     [PASS] null_rate[status]: observed=0.0 threshold=<= 0.05
     [PASS] null_rate[event_ts]: observed=0.0 threshold=<= 0.05
     [PASS] null_rate[coupon]: observed=0.0 threshold=<= 0.05
     [FAIL] uniqueness[order_id]: observed=50 threshold=0 duplicates

4) Lineage impact of changing orders.amount:
   depth 1  order_items        affected: line_total   via orders -> order_items
   depth 1  revenue_daily      affected: revenue      via orders -> revenue_daily
   depth 2  finance_dashboard  affected: revenue      via orders -> revenue_daily -> finance_dashboard

   changing only orders.status instead:
   depth 1  revenue_daily      affected: status
```

## How the hard parts work

**One predicate behind four modes.** Compatibility is defined as
reader/writer resolution, the way Avro and Confluent define it:
`can_read(reader, writer)` walks the reader's fields and reports where
resolution fails. BACKWARD is `can_read(new, old)` (new consumers read
old data), FORWARD is `can_read(old, new)`, FULL is both. Because the
modes are directions of one function, they cannot disagree about the
same change — the classic drift bug in table-driven implementations is
structurally impossible. The test suite pins the full matrix: every
change type against both directions, with rule codes asserted.

**The transitive trap.** Checking only against the latest version
allows v2-compatible-with-v1 and v3-compatible-with-v2 while v3 cannot
read v1 data that a lagging consumer still holds. Subjects can enable
transitive checking against every prior version; a test demonstrates
the same schema sequence accepted without it and rejected with it.

**Quality checks that explain themselves.** Every result carries the
observed value next to its threshold, and warnings fire at half the
fail threshold so drift is visible before it is an outage.
Distribution checks are scale-free: numeric mean shift in pooled
standard deviations, categorical shift as total variation distance.
High-cardinality fields (IDs) are excluded from categorical checks —
their TVD is ~1.0 between any two batches by construction, so checking
them would train teams to ignore the gate.

**Field-level impact through renames.** Lineage edges carry column
mappings (`amount → line_total → revenue`). Impact propagation is a
worklist algorithm that revisits a dataset when new fields reach it,
handling diamond graphs where two paths affect different fields.
Edges without mappings propagate conservatively: unknown means
"assume affected", never "assume safe".

## Tradeoffs and honest limitations

- **Scalar types only.** No nested records, arrays, or maps. Real
  schemas need them; the resolution rules extend recursively, but that
  code is not here and the README should not pretend otherwise.
- **In-memory registry.** No persistence, replication, or HTTP API.
  A restart loses version history; production registries are durable
  services on the producer path.
- **Thresholds are policy, not truth.** Freshness SLAs and distribution
  limits must be calibrated per dataset. Defaults here are reasonable
  starting points, not universal constants.
- **Lineage is declared, not inferred.** Edges and column mappings are
  supplied by the caller. Inferring them from SQL (the OpenLineage
  approach) is a much larger system.
- **Batch checks.** Rows are evaluated as a list in memory. Streaming
  gates would maintain running statistics instead of recomputing.

## Production mapping

| Contractline component | Production counterpart |
|---|---|
| Registry + modes | Confluent Schema Registry, AWS Glue Schema Registry |
| Compatibility rules | Avro schema resolution, Protobuf wire compatibility |
| Quality gates | Great Expectations, Soda, dbt tests, Monte Carlo |
| Distribution checks | Data observability / drift monitoring (whylogs, Evidently) |
| Lineage + impact | OpenLineage, DataHub, Marquez, dbt lineage |
| Dry-run `check()` | CI gate on schema pull requests |

## Benchmarks

Local, single machine, Python 3.12, synthetic data. Indicative only —
rerun `python3 benchmarks/bench.py` on your hardware.

```text
compatibility check (60-field schema, full mode): 4,066 checks/s
quality gate: 50,000 rows in 0.26s (192,296 rows/s, passed=True)
lineage impact: 4,386 downstream datasets found in 25.9ms (5,000-node graph)
```

Compatibility checking is cheap enough to run on every registration
and every CI build; there is no performance excuse for skipping it.

## Testing

29 `unittest` tests, including:

- **Compatibility matrix:** add/remove/widen/narrow/nullability/enum/
  rename changes × backward/forward, with rule codes asserted.
- **Transitive trap:** the v1→v2→v3 sequence that latest-only checking
  accepts and transitive checking rejects.
- **Impact oracle:** downstream impact equals a brute-force transitive
  closure over 30 randomized DAGs (seeded).
- **Gate degradation:** each check fails on a batch degraded in
  exactly its dimension; a clean batch with a different-ID baseline
  passes everything.

## Security notes

- No network, no file I/O, no third-party code in the core.
- Schema definitions are validated at construction (unknown types,
  duplicate fields, enum defaults outside the value set all raise).
- Conformance examples in reports include offending values; a
  deployment handling sensitive data should redact before logging.
- The registry is not authenticated — it is a library, and any service
  wrapper must add its own authn/authz on the producer path.

## Roadmap

- Nested record/array types with recursive resolution.
- JSON persistence for registry state (warm restarts, diffable in git).
- SQL column-lineage inference for a small SELECT subset.
- Streaming quality statistics (running mean/variance, reservoir
  sampling) for unbounded batches.

## Interview Q&A

**Backward vs forward compatibility — which do you pick?**
It depends on upgrade order. Backward (new reader, old data) lets
consumers upgrade first and is the common default: producers may
delete fields and add defaulted ones. Forward lets producers upgrade
first. Full is safest and most restrictive. The registry makes it a
per-subject policy because different datasets have different consumer
lag.

**Why check at registration instead of at read time?**
Because the producer is the one who can fix it, and registration is
the last moment the change is still free. Read-time checks convert a
preventable publish error into a consumer outage with better error
messages.

**What is the transitive compatibility trap?**
Pairwise-compatible steps can compose into an incompatible jump:
v3 reads v2, v2 reads v1, but v3 cannot read v1. If any consumer
still holds v1 data, latest-only checking breaks them. Transitive
mode checks the new schema against every prior version.

**How do you keep quality gates from becoming noise?**
Three ways: warnings at half the fail threshold so drift is seen
early, observed-vs-threshold in every result so failures explain
themselves, and excluding checks that cannot carry signal — like
distribution distance on ID fields, which is ~1.0 by construction.

**How does field-level impact handle incomplete lineage?**
Conservatively. Mapped edges propagate only the mapped fields;
unmapped edges propagate everything. Precision is earned by
maintaining mappings, and the incentive points the right
way: teams with good lineage get paged less.

## License

MIT — see `LICENSE`. Copyright (c) 2026 Om Durdi.
