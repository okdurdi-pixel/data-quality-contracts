"""Data-quality gates: freshness, volume, distribution, conformance.

A contract is more than a schema. Consumers also depend on data arriving
on time (freshness), in roughly the expected amount (volume), with the
shape they trained thresholds on (distribution), and actually conforming
to the declared schema. Each check returns pass / warn / fail with the
observed value next to the threshold, so a failing gate explains itself
in CI output without a dashboard.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from .schema import Field, Schema


class Status(Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    observed: float | int | str
    threshold: str
    detail: str = ""


@dataclass
class GateReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.status is not Status.FAIL for r in self.results)

    @property
    def failures(self) -> list[CheckResult]:
        return [r for r in self.results if r.status is Status.FAIL]

    @property
    def warnings(self) -> list[CheckResult]:
        return [r for r in self.results if r.status is Status.WARN]

    def summary(self) -> str:
        lines = [f"quality gate: {'PASS' if self.passed else 'FAIL'} "
                 f"({len(self.failures)} failures, {len(self.warnings)} warnings)"]
        for r in self.results:
            lines.append(
                f"  [{r.status.value.upper():4}] {r.name}: observed={r.observed} "
                f"threshold={r.threshold}" + (f" - {r.detail}" if r.detail else "")
            )
        return "\n".join(lines)


@dataclass
class QualityThresholds:
    freshness_sla_hours: float = 24.0
    min_rows: int = 1
    max_volume_change_pct: float = 50.0  # vs baseline row count
    max_null_rate: float = 0.05  # per required-ish field, as a fraction
    max_mean_shift_std: float = 0.5  # numeric mean shift, in pooled stddevs
    max_distribution_distance: float = 0.2  # categorical total variation
    unique_fields: tuple[str, ...] = ()


def parse_timestamp(value: object) -> float | None:
    """Epoch seconds from a float/int or ISO-8601 string; None if invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def value_conforms(value: object, schema_field: Field) -> bool:
    if value is None:
        return schema_field.nullable or schema_field.default is not None
    kind = schema_field.type
    if kind == "boolean":
        return isinstance(value, bool)
    if kind in ("int", "long"):
        return isinstance(value, int) and not isinstance(value, bool)
    if kind in ("float", "double"):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "enum":
        return value in schema_field.enum_values
    if kind == "timestamp":
        return parse_timestamp(value) is not None
    if kind == "date":
        if not isinstance(value, str):
            return False
        try:
            datetime.strptime(value, "%Y-%m-%d")
            return True
        except ValueError:
            return False
    if kind == "bytes":
        return isinstance(value, (bytes, bytearray))
    return False


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _pstdev(values: list[float], mean: float) -> float:
    if not values:
        return 0.0
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def total_variation_distance(a: Counter, b: Counter) -> float:
    """TVD between two categorical distributions, in [0, 1]."""
    total_a, total_b = sum(a.values()), sum(b.values())
    if total_a == 0 or total_b == 0:
        return 1.0
    keys = set(a) | set(b)
    return 0.5 * sum(
        abs(a.get(k, 0) / total_a - b.get(k, 0) / total_b) for k in keys
    )


class QualityGate:
    """Evaluates a batch of rows against a schema contract."""

    def __init__(
        self,
        schema: Schema,
        thresholds: QualityThresholds | None = None,
        *,
        timestamp_field: str | None = None,
    ) -> None:
        self.schema = schema
        self.thresholds = thresholds or QualityThresholds()
        self.timestamp_field = timestamp_field

    def evaluate(
        self,
        rows: list[dict],
        *,
        baseline_rows: list[dict] | None = None,
        now: float | None = None,
    ) -> GateReport:
        t = self.thresholds
        report = GateReport()
        report.results.append(self._volume(rows, baseline_rows))
        if self.timestamp_field:
            report.results.append(self._freshness(rows, now))
        report.results.append(self._conformance(rows))
        report.results.extend(self._null_rates(rows))
        report.results.extend(self._uniqueness(rows))
        if baseline_rows:
            report.results.extend(self._distribution(rows, baseline_rows))
        return report

    # -- individual checks --------------------------------------------------

    def _volume(self, rows, baseline_rows) -> CheckResult:
        t = self.thresholds
        if len(rows) < t.min_rows:
            return CheckResult(
                "volume", Status.FAIL, len(rows), f">= {t.min_rows} rows",
                "batch is empty or below the contracted minimum",
            )
        if baseline_rows:
            change_pct = abs(len(rows) - len(baseline_rows)) / len(baseline_rows) * 100
            status = (
                Status.FAIL if change_pct > t.max_volume_change_pct
                else Status.WARN if change_pct > t.max_volume_change_pct / 2
                else Status.PASS
            )
            return CheckResult(
                "volume", status, len(rows),
                f"within {t.max_volume_change_pct}% of baseline {len(baseline_rows)}",
                f"change {change_pct:.1f}%",
            )
        return CheckResult("volume", Status.PASS, len(rows), f">= {t.min_rows} rows")

    def _freshness(self, rows, now) -> CheckResult:
        t = self.thresholds
        stamps = [
            ts for row in rows
            if (ts := parse_timestamp(row.get(self.timestamp_field))) is not None
        ]
        if not stamps:
            return CheckResult(
                "freshness", Status.FAIL, "no timestamps",
                f"age <= {t.freshness_sla_hours}h",
                f"field {self.timestamp_field!r} missing or unparseable",
            )
        moment = now if now is not None else datetime.now(timezone.utc).timestamp()
        age_hours = max(0.0, (moment - max(stamps)) / 3600.0)
        status = (
            Status.PASS if age_hours <= t.freshness_sla_hours
            else Status.WARN if age_hours <= 2 * t.freshness_sla_hours
            else Status.FAIL
        )
        return CheckResult(
            "freshness", status, round(age_hours, 2),
            f"age <= {t.freshness_sla_hours}h",
            "age of newest record" if status is Status.PASS else "data is stale",
        )

    def _conformance(self, rows) -> CheckResult:
        violations = 0
        examples: list[str] = []
        known = set(self.schema.field_names())
        unknown_fields: set[str] = set()
        for index, row in enumerate(rows):
            unknown_fields |= set(row) - known
            for schema_field in self.schema.fields:
                if schema_field.name not in row:
                    if not schema_field.has_default:
                        violations += 1
                        if len(examples) < 3:
                            examples.append(
                                f"row {index}: missing {schema_field.name}")
                    continue
                if not value_conforms(row[schema_field.name], schema_field):
                    violations += 1
                    if len(examples) < 3:
                        examples.append(
                            f"row {index}: {schema_field.name}="
                            f"{row[schema_field.name]!r} is not {schema_field.type}"
                        )
        if violations:
            return CheckResult(
                "schema_conformance", Status.FAIL, violations, "0 violations",
                "; ".join(examples),
            )
        if unknown_fields:
            return CheckResult(
                "schema_conformance", Status.WARN, 0, "0 violations",
                f"undeclared fields present: {sorted(unknown_fields)}",
            )
        return CheckResult("schema_conformance", Status.PASS, 0, "0 violations")

    def _null_rates(self, rows) -> list[CheckResult]:
        if not rows:
            return []
        results = []
        for schema_field in self.schema.fields:
            if schema_field.nullable:
                continue  # nulls are contractual here
            nulls = sum(1 for row in rows if row.get(schema_field.name) is None)
            rate = nulls / len(rows)
            status = (
                Status.FAIL if rate > self.thresholds.max_null_rate
                else Status.WARN if rate > self.thresholds.max_null_rate / 2
                else Status.PASS
            )
            results.append(CheckResult(
                f"null_rate[{schema_field.name}]", status, round(rate, 4),
                f"<= {self.thresholds.max_null_rate}",
            ))
        return results

    def _uniqueness(self, rows) -> list[CheckResult]:
        results = []
        for name in self.thresholds.unique_fields:
            values = [row.get(name) for row in rows if row.get(name) is not None]
            duplicates = len(values) - len(set(values))
            results.append(CheckResult(
                f"uniqueness[{name}]",
                Status.FAIL if duplicates else Status.PASS,
                duplicates, "0 duplicates",
            ))
        return results

    def _distribution(self, rows, baseline_rows) -> list[CheckResult]:
        results = []
        for schema_field in self.schema.fields:
            if schema_field.type in ("int", "long", "float", "double"):
                current = [float(r[schema_field.name]) for r in rows
                           if isinstance(r.get(schema_field.name), (int, float))
                           and not isinstance(r.get(schema_field.name), bool)]
                baseline = [float(r[schema_field.name]) for r in baseline_rows
                            if isinstance(r.get(schema_field.name), (int, float))
                            and not isinstance(r.get(schema_field.name), bool)]
                if len(current) < 2 or len(baseline) < 2:
                    continue
                mean_c, mean_b = _mean(current), _mean(baseline)
                pooled = math.sqrt(
                    (_pstdev(current, mean_c) ** 2 + _pstdev(baseline, mean_b) ** 2) / 2
                )
                shift = abs(mean_c - mean_b) / pooled if pooled else (
                    0.0 if mean_c == mean_b else float("inf"))
                status = (
                    Status.FAIL if shift > self.thresholds.max_mean_shift_std
                    else Status.WARN
                    if shift > self.thresholds.max_mean_shift_std / 2
                    else Status.PASS
                )
                results.append(CheckResult(
                    f"distribution[{schema_field.name}]", status, round(shift, 3),
                    f"mean shift <= {self.thresholds.max_mean_shift_std} std",
                    f"mean {mean_b:.2f} -> {mean_c:.2f}",
                ))
            elif schema_field.type in ("string", "enum", "boolean"):
                current = Counter(r.get(schema_field.name) for r in rows
                                  if r.get(schema_field.name) is not None)
                baseline = Counter(r.get(schema_field.name) for r in baseline_rows
                                   if r.get(schema_field.name) is not None)
                if not current or not baseline:
                    continue
                # High-cardinality fields (IDs, free text) have TVD near
                # 1.0 between any two batches by construction; a
                # distribution check there is noise, not signal.
                if len(current) > 20 and len(current) > len(rows) // 2:
                    continue
                distance = total_variation_distance(current, baseline)
                status = (
                    Status.FAIL
                    if distance > self.thresholds.max_distribution_distance
                    else Status.WARN
                    if distance > self.thresholds.max_distribution_distance / 2
                    else Status.PASS
                )
                results.append(CheckResult(
                    f"distribution[{schema_field.name}]", status,
                    round(distance, 3),
                    f"TVD <= {self.thresholds.max_distribution_distance}",
                ))
        return results
