# Roadmap

This is a direction, not a delivery schedule or commitment to specific versions.

## First public alpha

The initial candidate provides a local Time-Native Application Framework, packaged CLI, Studio, versioned actions, managed history, replay, scenarios, conservative correction, optional SQLite storage, queries, validation, configuration, scheduling and explicit effect handling. The public release remains gated on security, licensing, acceptance, documentation, infrastructure isolation and owner approval.

## Next priorities

| Area | Direction | Evidence needed |
| --- | --- | --- |
| Reliability | Fix reproduced defects and tighten temporal contracts | Regression tests and cross-platform acceptance |
| Developer experience | Simplify ordinary application code without hiding important boundaries | Executable examples and representative comparisons |
| Storage evolution | Evaluate restricted schema migrations and historical compatibility | Restart, migration, rollback and correction evidence |
| Effects | Clarify explicit receipts, asynchronous integrations and uncertainty | Controlled failure and recovery tests |
| Performance | Profile representative workloads before optimizing | Reproducible measurements with tradeoffs |
| Ecosystem | Improve docs, examples, integration and contribution experience | External feedback and supported use cases |
| Stable API | Establish compatibility and migration policies | Explicit stability and release criteria |

No commitment to a production-ready server, distributed runtime, arbitrary historical replay or native acceleration. Prioritize reproduced problems and measurable outcomes over expanding feature count.

See [architecture decisions](docs/decisions/README.md), [engineering quality](docs/engineering/quality.md) and [changelog](CHANGELOG.md).
