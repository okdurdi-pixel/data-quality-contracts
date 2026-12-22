"""Contractline demo: registry gate, quality gate, lineage impact.

Run: python3 demo.py   (deterministic: fixed clock, synthetic data)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from contractline import (  # noqa: E402
    Field,
    IncompatibleSchemaError,
    LineageGraph,
    QualityGate,
    QualityThresholds,
    Schema,
    SchemaRegistry,
)

NOW = 1_700_000_000.0
HOUR = 3600.0

ORDERS_V1 = Schema("orders", (
    Field("order_id", "string"),
    Field("amount", "int"),
    Field("status", "enum", enum_values=("placed", "shipped", "cancelled")),
    Field("note", "string", nullable=True),
    Field("event_ts", "timestamp"),
))


def main() -> None:
    registry = SchemaRegistry()
    registry.configure("orders", "backward", transitive=True)
    v1 = registry.register("orders", ORDERS_V1, owner="checkout-team")
    print(f"registered orders v{v1.version} fingerprint={v1.fingerprint}")

    print("\n1) Producer tries to add a REQUIRED field 'region' (no default):")
    breaking = Schema("orders", ORDERS_V1.fields + (Field("region", "string"),))
    try:
        registry.register("orders", breaking)
    except IncompatibleSchemaError as error:
        print("   rejected by the registry:")
        for line in error.report.summary().splitlines():
            print(f"   {line}")

    print("\n2) Producer adds 'coupon' WITH a default, and widens amount int->long:")
    v2_schema = Schema("orders", tuple(
        Field("amount", "long") if f.name == "amount" else f
        for f in ORDERS_V1.fields
    ) + (Field("coupon", "string", default=""),))
    report = registry.check("orders", v2_schema)
    print("   " + report.summary().replace("\n", "\n   "))
    v2 = registry.register("orders", v2_schema)
    print(f"   registered orders v{v2.version} fingerprint={v2.fingerprint}")

    print("\n3) Quality gate on a degraded batch (stale, nulls, duplicates):")
    rows = []
    for i in range(100):
        rows.append({
            "order_id": f"ord-{i // 2}",  # every id duplicated
            "amount": None if i < 20 else 100 + i % 10,  # 20% nulls
            "status": "placed" if i % 2 else "shipped",
            "note": None,
            "event_ts": NOW - 72 * HOUR - i * 60,  # 3 days stale
            "coupon": "",
        })
    gate = QualityGate(
        v2_schema,
        QualityThresholds(freshness_sla_hours=24, max_null_rate=0.05,
                          unique_fields=("order_id",)),
        timestamp_field="event_ts",
    )
    print("   " + gate.evaluate(rows, now=NOW).summary().replace("\n", "\n   "))

    print("\n4) Lineage impact of changing orders.amount:")
    graph = LineageGraph()
    graph.add_edge("orders", "order_items",
                   {"order_id": "order_id", "amount": "line_total"})
    graph.add_edge("orders", "revenue_daily",
                   {"amount": "revenue", "status": "status"})
    graph.add_edge("order_items", "revenue_daily", {"line_total": "revenue"})
    graph.add_edge("revenue_daily", "finance_dashboard", {"revenue": "revenue"})
    graph.add_edge("users", "finance_dashboard")
    for impact in graph.downstream_impact("orders", {"amount"}):
        fields = ("all fields" if impact.affected_fields is None
                  else ", ".join(sorted(impact.affected_fields)))
        print(f"   depth {impact.depth}  {impact.dataset:<18} "
              f"affected: {fields:<12} via {' -> '.join(impact.path)}")
    print("\n   changing only orders.status instead:")
    for impact in graph.downstream_impact("orders", {"status"}):
        print(f"   depth {impact.depth}  {impact.dataset:<18} "
              f"affected: {', '.join(sorted(impact.affected_fields or []))}")


if __name__ == "__main__":
    main()
