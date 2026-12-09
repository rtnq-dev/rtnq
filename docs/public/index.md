# RTNQ

**Code the way you think.**

RTNQ (Rethink) is an experimental time-native application framework for Python.
Write models, business rules and versioned actions in ordinary Python; use
the same supported action logic to execute a change, verify a past event,
explore a hypothetical outcome or prepare a historical correction.

> RTNQ 0.1.0a1 — first public experimental Alpha. Available on
> [PyPI](https://pypi.org/project/rtnq/0.1.0a1/) and [GitHub](https://github.com/rtnq-dev/rtnq/releases/tag/v0.1.0a1).
> Public CI qualification covered Linux and Windows with Python 3.12, 3.13 and 3.14.

## Why time-native?

Most applications answer the question "What is the state now?" Business
software often needs more: what was true at an earlier revision, why a
change occurred, what would happen under a different input, and how a
historical error affects later decisions. RTNQ makes these questions part
of the application programming model instead of requiring each application
to build its own temporal infrastructure.

| Mode | Purpose |
| --- | --- |
| LIVE | Execute and record a business action. |
| REPLAY | Re-execute a recorded action and verify its evidence. |
| SIMULATE | Execute supported actions in an isolated hypothetical branch. |
| CORRECT | Preview a supported historical patch and explicitly reconcile the live state. |

## Learn RTNQ

1. [Get started](getting-started.md) — install from PyPI or a source checkout and run a project.
2. [Your first time-native application](four-modes.md) — learn the four modes by building a small inventory example.
3. [Programming model and boundaries](programming-model.md) — understand state, versions, transactions and external effects.
4. [Why RTNQ?](why-rtnq.md) — understand design goals and trade-offs and how RTNQ differs from ordinary Python and event sourcing.
5. [Save and reopen your application](persistence.md) — use SQLite without losing history.
6. [Troubleshooting](troubleshooting.md) — diagnose replay, validation, storage and scenario errors.
7. [API reference](api-reference.md) — find the complete API contracts.
8. [RTNQ Studio](studio.md) — inspect and explore your application locally.
9. [RTNQ Commerce](commerce.md) — explore a complete time-native business application.
10. [Practical examples](examples.md) — run focused demonstrations of common temporal workflows.
11. [Frequently asked questions](faq.md) — understand the scope, compatibility and trade-offs.

RTNQ is Python-compatible; it is not a new Python interpreter or a replacement
for Python. Its initial alpha is designed for trusted local development and
evaluation, using synthetic or non-sensitive data. It is not a production
server, security sandbox or distributed transaction system.

Apache License 2.0. Official project domain: rtnq.dev.
