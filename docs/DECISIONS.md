# Decision records

Short ADRs for the choices that shape Contractline.

## ADR-1: One reader/writer predicate behind all four modes

**Context.** Backward/forward/full compatibility is usually implemented
as a table of per-change rules, and the table drifts: the same change
gets judged differently depending on which mode's code path runs.

**Decision.** Implement only `can_read(reader, writer)` — can this
reader resolve data from that writer? BACKWARD, FORWARD, and FULL are
the two directions of that predicate. This is the Avro/Confluent
definition, taken literally.

**Consequences.** The compatibility matrix in the tests is a
consequence of one small function, and every verdict comes with
rule-coded reasons. New type promotions are added in exactly one
place (`type_can_read`).

## ADR-2: Enforcement at registration, not at consumption

**Context.** A contract checked only when a consumer reads is a
contract that breaks consumers first and explains later.

**Decision.** `SchemaRegistry.register` runs the compatibility check
and refuses to write a breaking version, raising with the full
report. `check()` exposes the same logic as a dry run for CI.

**Consequences.** Producers get the failure at publish time, in their
own pipeline, with the rule that fired. The registry must therefore be
available on the producer path — the same operational tradeoff real
schema registries make.

## ADR-3: Transitive checking as an explicit opt-in

**Context.** Checking only against the latest version permits the
classic trap: v2 compatible with v1, v3 compatible with v2, v3 unable
to read v1 data that a lagging consumer still holds.

**Decision.** Subjects can enable `transitive=True`, checking a new
schema against every prior version. The test suite demonstrates both
outcomes on the same schema sequence.

**Consequences.** Transitive subjects reject some changes that
latest-only subjects accept. That strictness is the point when
consumers lag; it is opt-in because it also slows legitimate evolution
for subjects whose consumers are known to be current.

## ADR-4: Warn at half the fail threshold

**Context.** Binary quality gates flip from green to red with no
warning, so drift is discovered as an outage.

**Decision.** Every thresholded check warns at half its fail value
(freshness warns past the SLA and fails past 2× SLA). The gate passes
with warnings; failures block.

**Consequences.** Teams see "volume down 30%" while it is still a
curiosity. The cost is warning noise if thresholds are set without
looking at baseline variance — a calibration problem, documented in
the README rather than solved by hiding warnings.

## ADR-5: Distribution checks exclude high-cardinality fields

**Context.** Total variation distance between two batches of unique
IDs is ~1.0 by construction. A distribution check on `order_id` fails
every batch and teaches teams to ignore the gate.

**Decision.** Categorical distribution checks skip fields whose
distinct count exceeds both 20 and half the row count. Numeric checks
use mean shift in pooled standard deviations, which is scale-free.

**Consequences.** Genuine distribution shift in a high-cardinality
categorical (say, free-text categories) goes unchecked. Uniqueness
and null-rate checks still cover those fields' common failure modes.

## ADR-6: Field-level lineage with conservative unknowns

**Context.** Dataset-level impact ("everything downstream of orders")
pages too many people; field-level impact needs column mappings,
which are often incomplete.

**Decision.** Edges carry optional column mappings. With a mapping,
only mapped fields propagate. Without one, impact propagates
conservatively — unknown mapping means "assume affected", never
"assume safe".

**Consequences.** Impact reports are precise where mappings exist and
honestly broad where they do not, which creates the right incentive:
teams that maintain mappings get paged less.
