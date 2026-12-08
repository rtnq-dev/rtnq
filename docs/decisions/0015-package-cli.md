# ADR-0015: Local package and explicit project CLI

Status: Proposed implementation decision · 2026-11-29

Context: The temporal runtime needs a practical installation and application
entry point before expanding into additional application services.

Decision: Use pyproject.toml with setuptools, a src layout, one development
version source and a standard console script. Start with a dependency-free
runtime and local new/check/run commands. Generate a small executable
application and versioned TOML manifest. Refuse overwrites. Run trusted
Python in a child process with the same interpreter and propagate exit status.

Alternatives: custom installer, global CLI configuration, implicit network
dependency installation, web server before a runnable local project.

Consequences: Local editable installation and wheel packaging are supported;
no public PyPI publication, project plugin discovery or full lifecycle
service. A clean-environment wheel smoke test guards packaging regressions.
See [Getting started](../guides/getting-started.md).
