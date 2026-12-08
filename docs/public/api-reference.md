# API reference

The public-facing guides teach the programming model; the existing
experimental specifications describe detailed behavior and restrictions.
This index does not imply that every proposed or private experimental
interface is a stable public API.

| Topic | Entry points | Specification |
| --- | --- | --- |
| Application and models | App, model, create, get, update, delete, register_models | [Model API](../specification/model-api-v0.1.md) |
| Field rules | field, require, strict, validate | [Validation API](../specification/validation-api-v0.1.md) |
| Derived fields | derived | [Derived API](../specification/derived-api-v0.1.md) |
| Queries | query, where, match, one, require_one, select | [Query API](../specification/query-api-v0.1.md) |
| Timeline | transaction, at, history | [Runtime API](../specification/runtime-api-v0.1.md) |
| Actions | action_ref, run, replay | [Replay API](../specification/replay-api-v0.1.md) |
| Scenarios | fork, scenario, simulate, compare, discard | [Scenario API](../specification/scenario-api-v0.1.md) |
| Corrections | correct, plan.at, plan.compare, plan.commit | [Correction API](../specification/correction-api-v0.1.md) |
| SQLite | database, database_mode | [Storage API](../specification/storage-api-v0.1.md) |
| Effects | ctx.effect, register_effect, dispatch | [Effect API](../specification/effect-api-v0.1.md) |
| Scheduling | schedule, run_due, simulate_schedule | [Scheduler API](../specification/scheduler-api-v0.1.md) |
| Configuration | config | [Configuration API](../specification/config-api-v0.1.md) |
| Lifecycle | launch, session, on_start, on_stop | [Lifecycle API](../specification/lifecycle-api-v0.1.md) |
| Logging | log | [Logging API](../specification/logging-api-v0.1.md) |
| Local HTTP | route, serve | [Web API](../specification/web-api-v0.1.md) |
| Studio | rtnq studio, app.studio | [Studio guide](../guides/studio.md) |

Return to the [documentation home](index.md).
