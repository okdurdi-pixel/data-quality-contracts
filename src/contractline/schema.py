"""Schemas and compatibility rules.

Compatibility is defined the way Avro and Confluent Schema Registry define
it, in terms of a *reader* schema resolving data written by a *writer*
schema:

* BACKWARD — the new schema (reader) can read data written by the old
  schema (writer). Consumers upgrade first. Deleting fields is safe;
  adding a field requires a default (old data has no value for it).
* FORWARD — the old schema (reader) can read data written by the new
  schema (writer). Producers upgrade first. Adding fields is safe;
  deleting a field is safe only if the old field had a default.
* FULL — both directions hold.
* NONE — no check (still reported, never enforced).

Everything reduces to one predicate, ``can_read(reader, writer)``, which
returns the list of resolution failures. The four modes are just the two
directions of that predicate, so the rules cannot drift apart.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum

SCALAR_TYPES = {
    "boolean", "int", "long", "float", "double",
    "string", "date", "timestamp", "bytes", "enum",
}

# Numeric widening lattice: a reader type may accept writer values of any
# narrower numeric type. Narrowing (double -> int) can lose data and is
# breaking. date -> timestamp is the one non-numeric promotion.
_NUMERIC_RANK = {"int": 1, "long": 2, "float": 3, "double": 4}
_PROMOTIONS = {("date", "timestamp")}


def type_can_read(reader_type: str, writer_type: str) -> bool:
    """True when ``reader_type`` can consume values of ``writer_type``."""
    if reader_type == writer_type:
        return True
    if reader_type in _NUMERIC_RANK and writer_type in _NUMERIC_RANK:
        return _NUMERIC_RANK[reader_type] >= _NUMERIC_RANK[writer_type]
    return (writer_type, reader_type) in _PROMOTIONS


class CompatibilityMode(Enum):
    BACKWARD = "backward"
    FORWARD = "forward"
    FULL = "full"
    NONE = "none"

    @classmethod
    def parse(cls, value: str | CompatibilityMode) -> CompatibilityMode:
        if isinstance(value, cls):
            return value
        try:
            return cls(value.lower())
        except ValueError:
            raise ValueError(f"unknown compatibility mode: {value!r}") from None


@dataclass(frozen=True)
class Field:
    name: str
    type: str
    nullable: bool = False
    default: object = None
    enum_values: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()  # previous names this field was known by
    deprecated: bool = False

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("field name must not be empty")
        if self.type not in SCALAR_TYPES:
            raise ValueError(f"unknown field type {self.type!r} for {self.name!r}")
        if self.type == "enum" and not self.enum_values:
            raise ValueError(f"enum field {self.name!r} needs enum_values")
        if self.type != "enum" and self.enum_values:
            raise ValueError(f"enum_values set on non-enum field {self.name!r}")
        if (
            self.type == "enum"
            and self.default is not None
            and self.default not in self.enum_values
        ):
            raise ValueError(f"default {self.default!r} not in enum {self.name!r}")

    @property
    def has_default(self) -> bool:
        return self.default is not None or self.nullable

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "default": self.default,
            "enum_values": list(self.enum_values),
            "aliases": list(self.aliases),
            "deprecated": self.deprecated,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Field:
        return cls(
            name=data["name"],
            type=data["type"],
            nullable=data.get("nullable", False),
            default=data.get("default"),
            enum_values=tuple(data.get("enum_values", ())),
            aliases=tuple(data.get("aliases", ())),
            deprecated=data.get("deprecated", False),
        )


@dataclass(frozen=True)
class Schema:
    name: str
    fields: tuple[Field, ...]

    def __post_init__(self) -> None:
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate field names in schema {self.name!r}")

    def field(self, name: str) -> Field | None:
        for f in self.fields:
            if f.name == name:
                return f
        return None

    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    def fingerprint(self) -> str:
        """Stable content hash: identical schemas hash identically
        regardless of dict ordering or process, so a registry can
        de-duplicate re-registrations."""
        canonical = json.dumps(
            {"name": self.name, "fields": [f.to_dict() for f in self.fields]},
            sort_keys=True, separators=(",", ":"), default=str,
        )
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {"name": self.name, "fields": [f.to_dict() for f in self.fields]}

    @classmethod
    def from_dict(cls, data: dict) -> Schema:
        return cls(
            name=data["name"],
            fields=tuple(Field.from_dict(f) for f in data["fields"]),
        )


@dataclass(frozen=True)
class Issue:
    """One breaking-change finding."""

    rule: str
    field: str
    direction: str  # "backward" | "forward"
    detail: str


@dataclass
class CompatibilityReport:
    mode: CompatibilityMode
    compatible: bool
    backward_compatible: bool
    forward_compatible: bool
    issues: list[Issue] = field(default_factory=list)  # for the requested mode
    changes: list[str] = field(default_factory=list)  # human-readable diff

    def summary(self) -> str:
        verdict = "COMPATIBLE" if self.compatible else "BREAKING"
        lines = [
            f"{verdict} under {self.mode.value} "
            f"(backward={'ok' if self.backward_compatible else 'breaking'}, "
            f"forward={'ok' if self.forward_compatible else 'breaking'})"
        ]
        lines += [f"  change: {c}" for c in self.changes]
        lines += [
            f"  [{i.direction}] {i.rule} on '{i.field}': {i.detail}"
            for i in self.issues
        ]
        return "\n".join(lines)


def _match_writer_field(reader_field: Field, writer: Schema) -> Field | None:
    """Find the writer field a reader field resolves from (name or alias)."""
    direct = writer.field(reader_field.name)
    if direct is not None:
        return direct
    for alias in reader_field.aliases:
        found = writer.field(alias)
        if found is not None:
            return found
    return None


def can_read(reader: Schema, writer: Schema, direction: str) -> list[Issue]:
    """Resolution failures when ``reader`` reads data written by ``writer``.

    Rules, per reader field:
    * absent in writer -> reader field needs a default or nullability;
    * present -> writer type must promote to reader type;
    * writer nullable + reader required -> old data may hold nulls the
      reader cannot accept;
    * enum reader must contain every writer value.
    Writer fields the reader does not know are ignored (that is what makes
    adding fields forward-compatible).
    """
    issues: list[Issue] = []
    for reader_field in reader.fields:
        writer_field = _match_writer_field(reader_field, writer)
        if writer_field is None:
            if not reader_field.has_default:
                issues.append(Issue(
                    rule="MISSING_FIELD_NO_DEFAULT",
                    field=reader_field.name,
                    direction=direction,
                    detail=(
                        f"reader requires '{reader_field.name}' but writer "
                        "does not provide it and no default is declared"
                    ),
                ))
            continue
        if not type_can_read(reader_field.type, writer_field.type):
            rule = (
                "TYPE_NARROWING"
                if reader_field.type in _NUMERIC_RANK
                and writer_field.type in _NUMERIC_RANK
                else "INCOMPATIBLE_TYPE"
            )
            issues.append(Issue(
                rule=rule,
                field=reader_field.name,
                direction=direction,
                detail=(
                    f"writer type {writer_field.type} cannot be read as "
                    f"{reader_field.type}"
                ),
            ))
        if writer_field.nullable and not reader_field.nullable:
            issues.append(Issue(
                rule="NULLABILITY_TIGHTENED",
                field=reader_field.name,
                direction=direction,
                detail="writer may produce null but reader requires a value",
            ))
        if reader_field.type == "enum" and writer_field.type == "enum":
            missing = set(writer_field.enum_values) - set(reader_field.enum_values)
            if missing:
                issues.append(Issue(
                    rule="ENUM_VALUE_REMOVED",
                    field=reader_field.name,
                    direction=direction,
                    detail=(
                        "writer may produce enum values the reader does not "
                        f"know: {sorted(missing)}"
                    ),
                ))
    return issues


def describe_changes(old: Schema, new: Schema) -> list[str]:
    changes: list[str] = []
    old_by_name = {f.name: f for f in old.fields}
    new_by_name = {f.name: f for f in new.fields}
    for f in new.fields:
        previous = old_by_name.get(f.name)
        if previous is None:
            renamed_from = next((a for a in f.aliases if a in old_by_name), None)
            if renamed_from:
                changes.append(f"field renamed: {renamed_from} -> {f.name} (alias kept)")
            else:
                suffix = "with default" if f.has_default else "REQUIRED, no default"
                changes.append(f"field added: {f.name} ({f.type}, {suffix})")
            continue
        if previous.type != f.type:
            changes.append(f"field {f.name}: type {previous.type} -> {f.type}")
        if previous.nullable != f.nullable:
            changes.append(
                f"field {f.name}: nullable {previous.nullable} -> {f.nullable}"
            )
        if previous.enum_values != f.enum_values:
            added = sorted(set(f.enum_values) - set(previous.enum_values))
            removed = sorted(set(previous.enum_values) - set(f.enum_values))
            if added:
                changes.append(f"field {f.name}: enum values added {added}")
            if removed:
                changes.append(f"field {f.name}: enum values removed {removed}")
        if f.deprecated and not previous.deprecated:
            changes.append(f"field {f.name}: marked deprecated")
    for f in old.fields:
        if f.name not in new_by_name and not any(
            f.name in nf.aliases for nf in new.fields
        ):
            changes.append(f"field removed: {f.name} ({f.type})")
    return changes


def check_compatibility(
    old: Schema, new: Schema, mode: str | CompatibilityMode = "backward"
) -> CompatibilityReport:
    """Evaluate ``new`` against ``old`` under the requested mode.

    Both directions are always computed and reported; ``compatible``
    reflects only the requested mode.
    """
    parsed = CompatibilityMode.parse(mode)
    backward_issues = can_read(reader=new, writer=old, direction="backward")
    forward_issues = can_read(reader=old, writer=new, direction="forward")
    backward_ok = not backward_issues
    forward_ok = not forward_issues
    if parsed is CompatibilityMode.BACKWARD:
        compatible, issues = backward_ok, backward_issues
    elif parsed is CompatibilityMode.FORWARD:
        compatible, issues = forward_ok, forward_issues
    elif parsed is CompatibilityMode.FULL:
        compatible = backward_ok and forward_ok
        issues = backward_issues + forward_issues
    else:  # NONE: report everything, enforce nothing
        compatible, issues = True, backward_issues + forward_issues
    return CompatibilityReport(
        mode=parsed,
        compatible=compatible,
        backward_compatible=backward_ok,
        forward_compatible=forward_ok,
        issues=issues,
        changes=describe_changes(old, new),
    )
