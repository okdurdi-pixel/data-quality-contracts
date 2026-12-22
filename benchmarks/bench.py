"""Local benchmarks for Contractline. Synthetic data, single machine.

Run: python3 benchmarks/bench.py
Numbers are indicative only - they depend on hardware and Python build.
"""

import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from contractline import (  # noqa: E402
    Field,
    LineageGraph,
    QualityGate,
    QualityThresholds,
    Schema,
    check_compatibility,
)

NOW = 1_700_000_000.0


def wide_schema(name: str, fields: int, widen: bool = False) -> Schema:
    return Schema(name, tuple(
        Field(f"field_{i}", "long" if widen and i % 3 == 0 else "int",
              nullable=i % 5 == 0)
        for i in range(fields)
    ))


def main() -> None:
    old, new = wide_schema("wide", 60), wide_schema("wide", 60, widen=True)
    start = time.perf_counter()
    for _ in range(2_000):
        check_compatibility(old, new, "full")
    elapsed = time.perf_counter() - start
    print(f"compatibility check (60-field schema, full mode): "
          f"{2_000 / elapsed:,.0f} checks/s")

    schema = Schema("orders", (
        Field("order_id", "string"),
        Field("amount", "double"),
        Field("status", "enum", enum_values=("placed", "shipped", "cancelled")),
        Field("event_ts", "timestamp"),
    ))
    rng = random.Random(42)
    rows = [{
        "order_id": f"ord-{i}",
        "amount": rng.gauss(120, 30),
        "status": rng.choice(["placed", "shipped", "cancelled"]),
        "event_ts": NOW - rng.randint(0, 3600),
    } for i in range(50_000)]
    gate = QualityGate(
        schema,
        QualityThresholds(unique_fields=("order_id",)),
        timestamp_field="event_ts",
    )
    start = time.perf_counter()
    baseline = [dict(row, order_id=f"base-{i}") for i, row in enumerate(rows)]
    report = gate.evaluate(rows, baseline_rows=baseline, now=NOW)
    elapsed = time.perf_counter() - start
    print(f"quality gate: {len(rows):,} rows in {elapsed:.2f}s "
          f"({len(rows) / elapsed:,.0f} rows/s, passed={report.passed})")

    graph = LineageGraph()
    layers, width = 50, 100  # 5,000 datasets in a layered DAG
    for layer in range(layers - 1):
        for i in range(width):
            graph.add_edge(f"l{layer}_d{i}", f"l{layer + 1}_d{(i * 7) % width}",
                           {"amount": "amount"})
            graph.add_edge(f"l{layer}_d{i}", f"l{layer + 1}_d{(i * 13 + 1) % width}",
                           {"amount": "amount"})
    start = time.perf_counter()
    impacts = graph.downstream_impact("l0_d0", {"amount"})
    elapsed = time.perf_counter() - start
    print(f"lineage impact: {len(impacts):,} downstream datasets found in "
          f"{elapsed * 1000:.1f}ms (5,000-node graph)")


if __name__ == "__main__":
    main()
