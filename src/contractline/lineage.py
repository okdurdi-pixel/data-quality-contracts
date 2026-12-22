"""Lineage graph and downstream impact analysis.

When a producer wants to change a schema, the question that matters is
"who breaks?" — transitively, and at field granularity. Edges carry an
optional column mapping (``{"amount": "order_total"}``) so impact can be
narrowed to the datasets that actually consume the changed fields,
instead of paging every downstream owner for every change.

Impact propagation is a worklist algorithm: a dataset is revisited when
newly affected fields reach it, which handles diamond-shaped graphs
where two paths affect different fields of the same dataset.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class CycleError(ValueError):
    """Raised when an edge would make the lineage graph cyclic."""


@dataclass
class Impact:
    dataset: str
    depth: int  # edges from the changed dataset
    affected_fields: set[str] | None  # None means "all fields"
    path: list[str]  # one concrete route from source to this dataset


@dataclass
class _Edge:
    upstream: str
    downstream: str
    column_map: dict[str, str] | None  # upstream field -> downstream field


@dataclass
class LineageGraph:
    _owners: dict[str, str] = field(default_factory=dict)
    _edges: list[_Edge] = field(default_factory=list)
    _downstream: dict[str, list[_Edge]] = field(default_factory=dict)
    _upstream: dict[str, list[_Edge]] = field(default_factory=dict)

    def add_dataset(self, name: str, owner: str = "") -> None:
        self._owners.setdefault(name, owner)
        self._downstream.setdefault(name, [])
        self._upstream.setdefault(name, [])

    def owner(self, name: str) -> str:
        return self._owners.get(name, "")

    def datasets(self) -> list[str]:
        return sorted(self._owners)

    def add_edge(
        self,
        upstream: str,
        downstream: str,
        column_map: dict[str, str] | None = None,
    ) -> None:
        """Record that ``downstream`` is built from ``upstream``.

        Raises :class:`CycleError` if the edge would close a cycle —
        lineage with a cycle has no valid build order and impact
        analysis on it never terminates conceptually.
        """
        if upstream == downstream:
            raise CycleError(f"self-loop on {upstream!r} is not lineage")
        self.add_dataset(upstream)
        self.add_dataset(downstream)
        if self._reachable(downstream, upstream):
            raise CycleError(
                f"edge {upstream} -> {downstream} would create a cycle"
            )
        edge = _Edge(upstream, downstream, dict(column_map) if column_map else None)
        self._edges.append(edge)
        self._downstream[upstream].append(edge)
        self._upstream[downstream].append(edge)

    def _reachable(self, start: str, target: str) -> bool:
        seen: set[str] = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(e.downstream for e in self._downstream.get(node, []))
        return False

    def topological_order(self) -> list[str]:
        """A valid build order (every dataset after its upstreams)."""
        indegree = {name: len(self._upstream[name]) for name in self._owners}
        ready = sorted(n for n, d in indegree.items() if d == 0)
        order: list[str] = []
        while ready:
            node = ready.pop(0)
            order.append(node)
            for edge in self._downstream[node]:
                indegree[edge.downstream] -= 1
                if indegree[edge.downstream] == 0:
                    ready.append(edge.downstream)
                    ready.sort()
        if len(order) != len(self._owners):  # pragma: no cover - guarded on insert
            raise CycleError("lineage graph contains a cycle")
        return order

    @staticmethod
    def _propagate(
        affected: set[str] | None, column_map: dict[str, str] | None
    ) -> set[str] | None:
        """Fields affected on the far side of one edge.

        ``None`` (all fields) propagates as all fields. With a column
        map, only mapped fields cross; without one, everything crosses
        (unknown mapping must be treated conservatively).
        """
        if affected is None:
            if column_map:
                return set(column_map.values())
            return None
        if column_map is None:
            return set(affected)
        return {column_map[f] for f in affected if f in column_map}

    def downstream_impact(
        self, dataset: str, changed_fields: set[str] | None = None
    ) -> list[Impact]:
        """Every dataset affected by a change to ``dataset``.

        ``changed_fields=None`` means a whole-schema change. With a field
        set, datasets reachable only through unmapped columns are
        correctly excluded. Results are sorted by depth, then name.
        """
        if dataset not in self._owners:
            raise KeyError(f"unknown dataset {dataset!r}")
        impacts: dict[str, Impact] = {}
        # Worklist items: (dataset, affected fields there, depth, path)
        worklist: list[tuple[str, set[str] | None, int, list[str]]] = [
            (dataset, set(changed_fields) if changed_fields else None, 0, [dataset])
        ]
        while worklist:
            node, affected, depth, path = worklist.pop(0)
            for edge in self._downstream[node]:
                crossed = self._propagate(affected, edge.column_map)
                if crossed is not None and not crossed:
                    continue  # this edge does not consume the changed fields
                target = edge.downstream
                existing = impacts.get(target)
                if existing is None:
                    impacts[target] = Impact(
                        dataset=target, depth=depth + 1,
                        affected_fields=crossed, path=path + [target],
                    )
                    worklist.append((target, crossed, depth + 1, path + [target]))
                else:
                    merged = self._merge(existing.affected_fields, crossed)
                    if merged != existing.affected_fields:
                        existing.affected_fields = merged
                        worklist.append(
                            (target, merged, existing.depth, existing.path))
        return sorted(impacts.values(), key=lambda i: (i.depth, i.dataset))

    def upstream_sources(self, dataset: str) -> list[Impact]:
        """Transitive upstreams of ``dataset`` (where its data comes from)."""
        if dataset not in self._owners:
            raise KeyError(f"unknown dataset {dataset!r}")
        impacts: dict[str, Impact] = {}
        worklist = [(dataset, 0, [dataset])]
        while worklist:
            node, depth, path = worklist.pop(0)
            for edge in self._upstream[node]:
                source = edge.upstream
                if source not in impacts:
                    impacts[source] = Impact(
                        dataset=source, depth=depth + 1,
                        affected_fields=None, path=path + [source],
                    )
                    worklist.append((source, depth + 1, path + [source]))
        return sorted(impacts.values(), key=lambda i: (i.depth, i.dataset))

    @staticmethod
    def _merge(a: set[str] | None, b: set[str] | None) -> set[str] | None:
        if a is None or b is None:
            return None
        return a | b
