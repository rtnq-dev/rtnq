# Frequently asked questions

## Is RTNQ a new programming language?

No. RTNQ is an application framework for the Python ecosystem. Models
and versioned actions are written in ordinary Python. No special compiler
or replacement interpreter is required.

## What is new about the programming model?

RTNQ combines managed application state, a committed timeline, versioned
business actions and four explicit temporal workflows. Supported business
logic can execute LIVE, verify a recorded action through REPLAY, explore
an alternative using SIMULATE, or prepare a constrained historical
correction through CORRECT. These are existing software concepts
combined into a coherent API, not a claim that event sourcing or
historical reconstruction was invented by RTNQ.

## Do I need to rewrite all my Python code?

No. Ordinary Python code and libraries remain available. Only managed
state and actions within the supported runtime contract gain temporal
behavior. Integrations must make nondeterministic observations explicit
and keep unmanaged side effects outside replayable logic.

## Is RTNQ faster than ordinary Python?

Not generally. The runtime does additional validation, state tracking and journal work, which may add runtime and storage overhead. Public reproducible performance comparisons and independent developer studies remain future work. See [Why RTNQ?](why-rtnq.md).

## Do I need a database?

No. App defaults to in-memory state. A local SQLite file can persist
the journal and reopen it with compatible model definitions and registered
action versions. See [persistence](persistence.md). No distributed
database or production migration guarantee is provided.

## Does REPLAY repeat payments, emails or other external operations?

Managed replay does not dispatch recorded effect intents. It verifies
supported action evidence in an isolated branch. Direct Python I/O
is not sandboxed, so trusted actions must follow the deterministic
runtime contract. Do not use the alpha for irreversible external operations.

## Can a simulation change live state?

The one-action simulate helper always discards its temporary branch.
An explicit scenario may be applied only when supported, current and
state-only, with a deliberate commit. Preview is not a promise about
future external events.

## Can I change anything in the past?

No. CORRECT patches supported stored fields after a selected committed
revision, verifies and recomputes a supported suffix, then optionally
appends reconciliation as a new revision. Original records are preserved.
Unsupported versions, effect history, prior corrections or stale
plans can prevent application. See [the correction contract](../specification/correction-api-v0.1.md).

## Is RTNQ Studio a production admin console?

No. Studio is a trusted local developer tool for inspecting history
and exploring temporal operations with explicit permissions.
It is not an authenticated remote administration service.
See [Studio](studio.md).

## Which Python versions are tested?

Public CI qualification has covered core and installed-package
checks on Linux and Windows for Python 3.12, 3.13 and 3.14. Python
3.12 remains the teaching baseline. Other systems and versions are
not established by these checks.

## Can I install RTNQ from PyPI?

Yes. The first experimental Alpha is available on [PyPI](https://pypi.org/project/rtnq/0.1.0a1/).
Use an isolated Python 3.12+ environment and install the exact version:

```sh
python -m pip install rtnq==0.1.0a1
```

See [Getting started](getting-started.md) for platform-specific instructions.

## Can I use RTNQ commercially?

The source is licensed under Apache License 2.0, subject to its terms.
The experimental alpha is intended for trusted local evaluation. Licensing does not establish production
readiness or support commitments.

## Is RTNQ suitable for production?

Not at this stage. The alpha has a limited trusted-local scope.
No production safety, remote exactly-once delivery, authenticated
web server or arbitrary schema migration is guaranteed. Use synthetic
or non-sensitive data. See [programming boundaries](programming-model.md)
and the [security policy](../../SECURITY.md).

Return to the [documentation home](index.md).
