# Changelog

All notable changes to Contractline are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions
follow [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-22

### Added

- Schema model (scalar types, enums, nullability, defaults, aliases)
  with stable content fingerprints.
- Compatibility engine: backward / forward / full / none modes derived
  from a single reader/writer resolution predicate, with rule-coded
  breaking-change reports.
- Versioned registry that rejects breaking registrations, supports
  transitive checks and dry-run CI gates, and de-duplicates identical
  schemas.
- Quality gates: freshness, volume vs baseline, schema conformance,
  null rates, uniqueness, numeric mean-shift and categorical
  distribution (total variation) checks.
- Lineage DAG with cycle rejection, topological order, and field-level
  downstream impact analysis through column mappings.
- Interactive web demo, local benchmarks, architecture and decision docs.
