"""Tests for Contractline. Run: python3 -m unittest discover -s tests -v"""

import random
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from contractline import (  # noqa: E402
    CycleError,
    Field,
    IncompatibleSchemaError,
    LineageGraph,
    QualityGate,
    QualityThresholds,
    Schema,
    SchemaRegistry,
    Status,
    check_compatibility,
)
from contractline.checks import total_variation_distance  # noqa: E402

NOW = 1_700_000_000.0
HOUR = 3600.0


def orders_v1() -> Schema:
    return Schema("orders", (
        Field("order_id", "string"),
        Field("amount", "int"),
        Field("status", "enum", enum_values=("placed", "shipped", "cancelled")),
        Field("note", "string", nullable=True),
    ))


def with_fields(base: Schema, *extra: Field) -> Schema:
    return Schema(base.name, base.fields + extra)


def replacing(base: Schema, replacement: Field) -> Schema:
    return Schema(base.name, tuple(
        replacement if f.name == replacement.name else f for f in base.fields))


def without(base: Schema, name: str) -> Schema:
    return Schema(base.name, tuple(f for f in base.fields if f.name != name))


class CompatibilityMatrixTests(unittest.TestCase):
    """The full matrix: each change x each direction, pinned explicitly."""

    def assertModes(self, old, new, backward, forward):
        report = check_compatibility(old, new, "full")
        self.assertEqual(report.backward_compatible, backward,
                         f"backward: {report.summary()}")
        self.assertEqual(report.forward_compatible, forward,
                         f"forward: {report.summary()}")
        self.assertEqual(report.compatible, backward and forward)

    def test_add_field_matrix(self):
        cases = [
            # (new field, backward, forward)
            (Field("coupon", "string", default=""), True, True),
            (Field("gift_wrap", "boolean", nullable=True), True, True),
            (Field("region", "string"), False, True),  # required, no default
        ]
        for new_field, backward, forward in cases:
            with self.subTest(field=new_field.name):
                self.assertModes(orders_v1(), with_fields(orders_v1(), new_field),
                                 backward, forward)
        report = check_compatibility(
            orders_v1(), with_fields(orders_v1(), Field("region", "string")),
            "backward")
        self.assertEqual(report.issues[0].rule, "MISSING_FIELD_NO_DEFAULT")

    def test_remove_field_matrix(self):
        # Removing a required field breaks the old reader (forward);
        # removing a nullable one is safe both ways.
        self.assertModes(orders_v1(), without(orders_v1(), "amount"),
                         backward=True, forward=False)
        self.assertModes(orders_v1(), without(orders_v1(), "note"),
                         backward=True, forward=True)

    def test_type_change_matrix(self):
        widened = replacing(orders_v1(), Field("amount", "long"))
        self.assertModes(orders_v1(), widened, backward=True, forward=False)
        report = check_compatibility(orders_v1(), widened, "forward")
        self.assertEqual(report.issues[0].rule, "TYPE_NARROWING")
        # Narrowing is the mirror image.
        self.assertModes(widened, orders_v1(), backward=False, forward=True)
        # Unrelated type breaks both directions.
        as_string = replacing(orders_v1(), Field("amount", "string"))
        self.assertModes(orders_v1(), as_string, backward=False, forward=False)
        report = check_compatibility(orders_v1(), as_string, "full")
        self.assertTrue(all(i.rule == "INCOMPATIBLE_TYPE" for i in report.issues))
        # date -> timestamp is a promotion, like numeric widening.
        old = Schema("events", (Field("day", "date"),))
        new = Schema("events", (Field("day", "timestamp"),))
        self.assertModes(old, new, backward=True, forward=False)

    def test_nullability_matrix(self):
        tightened = replacing(orders_v1(), Field("note", "string"))
        self.assertModes(orders_v1(), tightened, backward=False, forward=True)
        report = check_compatibility(orders_v1(), tightened, "backward")
        self.assertEqual(report.issues[0].rule, "NULLABILITY_TIGHTENED")
        loosened = replacing(orders_v1(), Field("order_id", "string", nullable=True))
        self.assertModes(orders_v1(), loosened, backward=True, forward=False)

    def test_enum_matrix(self):
        added = replacing(orders_v1(), Field(
            "status", "enum",
            enum_values=("placed", "shipped", "cancelled", "refunded")))
        self.assertModes(orders_v1(), added, backward=True, forward=False)
        removed = replacing(orders_v1(), Field(
            "status", "enum", enum_values=("placed", "shipped")))
        self.assertModes(orders_v1(), removed, backward=False, forward=True)
        report = check_compatibility(orders_v1(), removed, "backward")
        self.assertEqual(report.issues[0].rule, "ENUM_VALUE_REMOVED")

    def test_rename_matrix(self):
        def renamed(with_alias: bool) -> Schema:
            return Schema("orders", tuple(
                Field("total_amount", "int",
                      aliases=("amount",) if with_alias else ())
                if f.name == "amount" else f
                for f in orders_v1().fields))
        report = check_compatibility(orders_v1(), renamed(True), "backward")
        self.assertTrue(report.compatible, report.summary())
        self.assertTrue(any("renamed" in c for c in report.changes))
        report = check_compatibility(orders_v1(), renamed(False), "backward")
        self.assertFalse(report.compatible)

    def test_none_mode_reports_but_never_blocks(self):
        new = with_fields(orders_v1(), Field("region", "string"))
        report = check_compatibility(orders_v1(), new, "none")
        self.assertTrue(report.compatible)
        self.assertFalse(report.backward_compatible)
        self.assertTrue(report.issues)

    def test_identical_schemas_are_compatible(self):
        self.assertModes(orders_v1(), orders_v1(), backward=True, forward=True)

    def test_invalid_schema_definitions_rejected(self):
        with self.assertRaises(ValueError):
            Field("x", "varchar")
        with self.assertRaises(ValueError):
            Field("x", "enum")  # no values
        with self.assertRaises(ValueError):
            Schema("dup", (Field("a", "int"), Field("a", "int")))


class RegistryTests(unittest.TestCase):
    def test_versioning_and_idempotent_reregistration(self):
        registry = SchemaRegistry()
        v1 = registry.register("orders", orders_v1(), owner="checkout")
        again = registry.register("orders", orders_v1())
        self.assertEqual(v1.version, 1)
        self.assertEqual(again.version, 1)  # same fingerprint, no new version
        v2 = registry.register(
            "orders", with_fields(orders_v1(), Field("coupon", "string", default="")))
        self.assertEqual(v2.version, 2)
        self.assertEqual(registry.get("orders").version, 2)
        self.assertEqual(registry.get("orders", 1).fingerprint, v1.fingerprint)
        self.assertEqual(len(registry.history("orders")), 2)

    def test_breaking_registration_is_rejected_with_report(self):
        registry = SchemaRegistry()
        registry.register("orders", orders_v1())
        breaking = with_fields(orders_v1(), Field("region", "string"))
        with self.assertRaises(IncompatibleSchemaError) as ctx:
            registry.register("orders", breaking)
        self.assertFalse(ctx.exception.report.compatible)
        self.assertEqual(len(registry.history("orders")), 1)  # nothing written

    def test_dry_run_check_for_ci(self):
        registry = SchemaRegistry()
        self.assertIsNone(registry.check("orders", orders_v1()))
        registry.register("orders", orders_v1())
        report = registry.check(
            "orders", with_fields(orders_v1(), Field("region", "string")))
        self.assertFalse(report.compatible)

    def test_transitive_check_catches_lagging_consumers(self):
        # Classic transitive trap: each step is backward-compatible with
        # its predecessor, but v3 cannot read v1 data.
        #   v1: {a}            v2: {a, b=default}   v3: {b required}
        # v3 reads v2 fine (b present, a ignored); v3 reading v1 fails
        # because b is required and v1 never wrote it.
        registry = SchemaRegistry()
        registry.configure("events", "backward", transitive=True)
        registry.register("events", Schema("events", (Field("a", "int"),)))
        registry.register("events", Schema("events", (
            Field("a", "int"), Field("b", "int", default=0))))
        with self.assertRaises(IncompatibleSchemaError):
            registry.register("events", Schema("events", (Field("b", "int"),)))

        # Without transitive checking the same v3 is accepted, which is
        # exactly how lagging consumers get broken in production.
        lax = SchemaRegistry()
        lax.register("events", Schema("events", (Field("a", "int"),)))
        lax.register("events", Schema("events", (
            Field("a", "int"), Field("b", "int", default=0))))
        accepted = lax.register("events", Schema("events", (Field("b", "int"),)))
        self.assertEqual(accepted.version, 3)

    def test_fingerprint_stable_across_construction(self):
        a = orders_v1()
        b = Schema.from_dict(a.to_dict())
        self.assertEqual(a.fingerprint(), b.fingerprint())


def good_rows(n=100, newest=NOW):
    return [
        {
            "order_id": f"ord-{i}",
            "amount": 100 + (i % 10),
            "status": "placed" if i % 2 else "shipped",
            "note": None,
            "event_ts": newest - i * 60,
        }
        for i in range(n)
    ]


def gate_schema():
    return Schema("orders", orders_v1().fields + (Field("event_ts", "timestamp"),))


class QualityGateTests(unittest.TestCase):
    def make_gate(self, **threshold_kwargs):
        return QualityGate(
            gate_schema(),
            QualityThresholds(unique_fields=("order_id",), **threshold_kwargs),
            timestamp_field="event_ts",
        )

    def test_clean_batch_passes(self):
        report = self.make_gate().evaluate(good_rows(), now=NOW)
        self.assertTrue(report.passed, report.summary())
        # Baseline with completely different IDs must not trip the
        # categorical distribution check (IDs are high-cardinality).
        baseline = good_rows()
        for i, row in enumerate(baseline):
            row["order_id"] = f"other-{i}"
        report = self.make_gate().evaluate(
            good_rows(), baseline_rows=baseline, now=NOW)
        self.assertTrue(report.passed, report.summary())
        self.assertNotIn("distribution[order_id]",
                         [r.name for r in report.results])

    def test_stale_data_fails_freshness(self):
        rows = good_rows(newest=NOW - 72 * HOUR)
        report = self.make_gate(freshness_sla_hours=24).evaluate(rows, now=NOW)
        freshness = next(r for r in report.results if r.name == "freshness")
        self.assertEqual(freshness.status, Status.FAIL)
        self.assertFalse(report.passed)

    def test_volume_collapse_vs_baseline_fails(self):
        report = self.make_gate().evaluate(
            good_rows(10), baseline_rows=good_rows(100), now=NOW)
        volume = next(r for r in report.results if r.name == "volume")
        self.assertEqual(volume.status, Status.FAIL)

    def test_null_spike_fails(self):
        rows = good_rows()
        for row in rows[:30]:
            row["amount"] = None
        report = self.make_gate(max_null_rate=0.05).evaluate(rows, now=NOW)
        null_check = next(r for r in report.results
                          if r.name == "null_rate[amount]")
        self.assertEqual(null_check.status, Status.FAIL)

    def test_schema_conformance_catches_wrong_types(self):
        rows = good_rows()
        rows[0]["amount"] = "one hundred"
        rows[1]["status"] = "lost"  # not an enum value
        report = self.make_gate().evaluate(rows, now=NOW)
        conformance = next(r for r in report.results
                           if r.name == "schema_conformance")
        self.assertEqual(conformance.status, Status.FAIL)
        self.assertEqual(conformance.observed, 2)

    def test_duplicate_ids_fail_uniqueness(self):
        rows = good_rows()
        rows[1]["order_id"] = rows[0]["order_id"]
        report = self.make_gate().evaluate(rows, now=NOW)
        unique = next(r for r in report.results
                      if r.name == "uniqueness[order_id]")
        self.assertEqual(unique.status, Status.FAIL)

    def test_distribution_shift_detected(self):
        baseline = good_rows(200)
        shifted = good_rows(200)
        for row in shifted:
            row["amount"] += 500  # mean shift far beyond 0.5 std
            row["status"] = "cancelled"  # categorical flip
        report = self.make_gate().evaluate(
            shifted, baseline_rows=baseline, now=NOW)
        amount = next(r for r in report.results
                      if r.name == "distribution[amount]")
        status = next(r for r in report.results
                      if r.name == "distribution[status]")
        self.assertEqual(amount.status, Status.FAIL)
        self.assertEqual(status.status, Status.FAIL)

    def test_total_variation_distance_bounds(self):
        a = Counter({"x": 50, "y": 50})
        self.assertEqual(total_variation_distance(a, a), 0.0)
        self.assertEqual(
            total_variation_distance(a, Counter({"z": 100})), 1.0)


def sample_lineage() -> LineageGraph:
    graph = LineageGraph()
    graph.add_edge("orders", "order_items", {"order_id": "order_id",
                                              "amount": "line_total"})
    graph.add_edge("orders", "revenue_daily", {"amount": "revenue",
                                               "status": "status"})
    graph.add_edge("order_items", "revenue_daily", {"line_total": "revenue"})
    graph.add_edge("revenue_daily", "finance_dashboard",
                   {"revenue": "revenue"})
    graph.add_edge("users", "finance_dashboard")  # unmapped edge
    return graph


class LineageTests(unittest.TestCase):
    def test_downstream_impact_is_transitive(self):
        impacts = sample_lineage().downstream_impact("orders")
        names = [i.dataset for i in impacts]
        self.assertEqual(
            set(names), {"order_items", "revenue_daily", "finance_dashboard"})
        depths = {i.dataset: i.depth for i in impacts}
        self.assertEqual(depths["finance_dashboard"], 2)  # shortest path wins

    def test_field_level_impact_narrows_scope(self):
        impacts = sample_lineage().downstream_impact("orders", {"status"})
        names = {i.dataset for i in impacts}
        # Only revenue_daily consumes status, and it does not forward it.
        self.assertEqual(names, {"revenue_daily"})
        self.assertEqual(impacts[0].affected_fields, {"status"})

    def test_field_impact_propagates_through_renames(self):
        impacts = sample_lineage().downstream_impact("orders", {"amount"})
        by_name = {i.dataset: i for i in impacts}
        self.assertEqual(by_name["order_items"].affected_fields, {"line_total"})
        self.assertIn("revenue", by_name["revenue_daily"].affected_fields)
        self.assertIn("finance_dashboard", by_name)

    def test_cycle_rejected(self):
        graph = sample_lineage()
        with self.assertRaises(CycleError):
            graph.add_edge("finance_dashboard", "orders")
        with self.assertRaises(CycleError):
            graph.add_edge("orders", "orders")

    def test_topological_order_respects_edges(self):
        order = sample_lineage().topological_order()
        position = {name: i for i, name in enumerate(order)}
        self.assertLess(position["orders"], position["order_items"])
        self.assertLess(position["revenue_daily"], position["finance_dashboard"])
        self.assertLess(position["users"], position["finance_dashboard"])

    def test_upstream_sources(self):
        sources = sample_lineage().upstream_sources("finance_dashboard")
        self.assertEqual(
            {s.dataset for s in sources},
            {"orders", "order_items", "revenue_daily", "users"},
        )

    def test_impact_matches_brute_force_closure_on_random_dags(self):
        rng = random.Random(99)
        for _ in range(30):
            n = rng.randint(4, 14)
            nodes = [f"d{i}" for i in range(n)]
            graph = LineageGraph()
            edges = []
            for i in range(n):
                for j in range(i + 1, n):  # i<j keeps it acyclic
                    if rng.random() < 0.25:
                        graph.add_edge(nodes[i], nodes[j])
                        edges.append((nodes[i], nodes[j]))
            for node in nodes:
                graph.add_dataset(node)
            # Brute-force transitive closure oracle.
            adjacency = {node: set() for node in nodes}
            for up, down in edges:
                adjacency[up].add(down)
            for source in nodes:
                reached, stack = set(), [source]
                while stack:
                    current = stack.pop()
                    for nxt in adjacency[current]:
                        if nxt not in reached:
                            reached.add(nxt)
                            stack.append(nxt)
                got = {i.dataset for i in graph.downstream_impact(source)}
                self.assertEqual(got, reached, f"source={source}")


if __name__ == "__main__":
    unittest.main()
