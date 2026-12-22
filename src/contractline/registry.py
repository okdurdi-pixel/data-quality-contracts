"""Versioned schema registry with compatibility enforcement.

The registry is the gate: a producer cannot publish a breaking schema
version by accident, because registration itself runs the compatibility
check against the subject's history and refuses the write. Checking only
the latest version is the default; ``transitive=True`` checks against
every prior version, which matters when consumers lag several versions
behind (the reason Confluent offers transitive modes).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .schema import (
    CompatibilityMode,
    CompatibilityReport,
    Schema,
    check_compatibility,
)


class IncompatibleSchemaError(ValueError):
    """Raised when a registration would break the subject's contract."""

    def __init__(self, subject: str, report: CompatibilityReport) -> None:
        self.subject = subject
        self.report = report
        super().__init__(
            f"schema for {subject!r} rejected:\n{report.summary()}"
        )


@dataclass
class RegisteredSchema:
    subject: str
    version: int
    schema: Schema
    fingerprint: str
    owner: str = ""


@dataclass
class _Subject:
    mode: CompatibilityMode
    transitive: bool
    versions: list[RegisteredSchema] = field(default_factory=list)


class SchemaRegistry:
    def __init__(self) -> None:
        self._subjects: dict[str, _Subject] = {}

    def configure(
        self,
        subject: str,
        mode: str | CompatibilityMode = "backward",
        *,
        transitive: bool = False,
    ) -> None:
        """Set the compatibility policy for a subject (before or after
        first registration; applies to subsequent registrations)."""
        parsed = CompatibilityMode.parse(mode)
        existing = self._subjects.get(subject)
        if existing is None:
            self._subjects[subject] = _Subject(mode=parsed, transitive=transitive)
        else:
            existing.mode = parsed
            existing.transitive = transitive

    def register(
        self,
        subject: str,
        schema: Schema,
        *,
        owner: str = "",
        mode: str | CompatibilityMode | None = None,
        transitive: bool | None = None,
    ) -> RegisteredSchema:
        """Register ``schema`` as the next version of ``subject``.

        Re-registering an identical schema returns the existing version
        (idempotent producer restarts). A breaking schema raises
        :class:`IncompatibleSchemaError` carrying the full report.
        """
        if subject not in self._subjects:
            self.configure(subject, mode or "backward",
                           transitive=bool(transitive))
        state = self._subjects[subject]
        effective_mode = CompatibilityMode.parse(mode) if mode else state.mode
        effective_transitive = state.transitive if transitive is None else transitive

        fingerprint = schema.fingerprint()
        for existing in state.versions:
            if existing.fingerprint == fingerprint:
                return existing

        if state.versions:
            targets = (
                state.versions if effective_transitive else state.versions[-1:]
            )
            for target in targets:
                report = check_compatibility(
                    target.schema, schema, effective_mode
                )
                if not report.compatible:
                    raise IncompatibleSchemaError(subject, report)

        registered = RegisteredSchema(
            subject=subject,
            version=len(state.versions) + 1,
            schema=schema,
            fingerprint=fingerprint,
            owner=owner,
        )
        state.versions.append(registered)
        return registered

    def check(
        self,
        subject: str,
        schema: Schema,
        mode: str | CompatibilityMode | None = None,
    ) -> CompatibilityReport | None:
        """Dry-run compatibility against the latest version (CI gate).

        Returns None when the subject has no versions yet.
        """
        state = self._subjects.get(subject)
        if state is None or not state.versions:
            return None
        effective = CompatibilityMode.parse(mode) if mode else state.mode
        return check_compatibility(state.versions[-1].schema, schema, effective)

    def get(self, subject: str, version: int | None = None) -> RegisteredSchema:
        state = self._subjects.get(subject)
        if state is None or not state.versions:
            raise KeyError(f"unknown subject {subject!r}")
        if version is None:
            return state.versions[-1]
        for registered in state.versions:
            if registered.version == version:
                return registered
        raise KeyError(f"subject {subject!r} has no version {version}")

    def history(self, subject: str) -> list[RegisteredSchema]:
        state = self._subjects.get(subject)
        return list(state.versions) if state else []

    def subjects(self) -> list[str]:
        return sorted(self._subjects)
