# ADR-0002: Python compatibility and inferred types

Status: Accepted direction · 2026-11-29

Decision: Avoid mandatory type annotations. Infer types from assigned values. Preserve ordinary Python dynamic typing and the Python ecosystem. Favor model factories and automatic constructors over required class boilerplate.

Alternative: A new grammar or mandatory static annotations.

Consequences: Exact model APIs, stable-schema enforcement, serialization and schema evolution are proposals requiring further design. A stable schema may be opt-in; no permanent type inference from null.
