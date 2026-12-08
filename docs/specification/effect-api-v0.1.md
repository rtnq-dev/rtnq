# Effect API — explicit intents and dispatch

Status: experimental implementation contract; public API is unstable.
See [Runtime API](runtime-api-v0.1.md) and [Scenario API](scenario-api-v0.1.md).

## Usage

```python
def sell(target, product):
    with target.transaction(action="sale") as tx:
        tx.update(product, quantity=tx.get(product).fields["quantity"] - 1)
        return tx.effect("notify", message="Product sold")

sent = []
live.register_effect("notify", sent.append)
branch = live.fork()
sell(branch, product)
assert len(branch.compare().effect_intents) == 1
assert not sent
branch.discard()
intent_id = sell(live, product)
assert not sent
live.dispatch(intent_id)
assert len(sent) == 1
```

## Contract

- `tx.effect(name, **payload)` stages a validated, detached payload, nonempty
  name and opaque intent ID. A commit records ordered intents atomically with
  state changes in memory or SQLite. Effect-only transactions advance the revision.
  Failed transactions (including clock validation) publish neither state nor
  intents. Merely committing does not execute a handler.
- Simulations use the same transaction API, but capture intents in branch
  history only. `compare().effect_intents` returns all committed branch
  intents, including those from effect-only commits, not just a net diff.
  A branch cannot be committed if it has any intents. Discard is terminal.
  Existing live intents at the fork base are not inherited.
- `Timeline.effects()` returns detached committed live intents, commit revision
  and current dispatch status: pending, running, succeeded or uncertain.
  Status is operational metadata, not a historical revision or remote receipt.
  Reconstruction and inspection do not dispatch anything.
- `register_effect(name, handler)` configures a trusted synchronous callable on an idle
  live timeline; duplicate names are rejected. A handler receives a detached
  EffectIntent. Its return value is ignored; awaitable returns are rejected and marked uncertain. Use intent.id as an external
  idempotency key if supported. Do not store secrets in payloads.
- `dispatch(id)` explicitly claims one pending live intent under the timeline
  lock, invokes its handler outside that lock, and records success on normal
  return. Unknown ID, missing handler or nonpending status raises
  EffectDispatchError. A missing handler leaves the intent pending.
  A handler exception marks the intent uncertain and is re-raised. No retry
  or reset API exists. Reentrant/concurrent dispatch of the same ID cannot
  claim it twice in one memory instance; SQLite additionally persists claims across handles and restarts. Dispatch order is caller-selected.
- Register/dispatch operations are rejected during active live or scenario
  transactions on the same timeline, even if a pending live intent exists.
  A handler already started outside a transaction is not cancelled by a later
  simulation. Handlers can execute arbitrary trusted Python; other timelines,
  direct network calls and arbitrary Python I/O are outside isolation.
- SQLite persists the outbox and claim status; see [Storage API](storage-api-v0.1.md). No external exactly-once guarantee, worker, effect result
  recording, compensations, fixture-based external reads, or automatic retries.
  Memory-only process loss loses state and status; interrupted persisted claims are blocked. A handler can perform a remote action
  then raise; the outcome is uncertain, not proof of failure. Do not use this
  memory implementation for production payments or irreversible operations.

The first adapter example is a local list, not a real service.
See [example](../../examples/effect_basics.py) and [tests](../../tests/test_effects.py).


## Native asynchronous dispatch (DX05 staged format-1 candidate)

This section describes experimental native async dispatch in the alpha candidate, not a production-certified API. See [async effect tests](../../tests/test_async_effects.py) and [reconciliation tests](../../tests/test_async_reconciliation.py).

`Timeline.register_async_effect(name, handler)` and `App.register_async_effect(name, handler)` explicitly register a native coroutine function. Sync and async handlers share one name namespace. `await timeline.dispatch_async(intent_id)` (or `await app.dispatch_async(intent_id)`) claims a pending live intent before invoking the handler and returns detached EffectStatus on normal completion. Calling the wrong dispatch method, missing handlers, duplicate registrations and invalid live context are rejected; the wrong dispatch method does not claim the intent.

```python
async def send(intent):
    # A synthetic host-owned async client; no active RTNQ transaction.
    await client.submit(intent.payload, request_id=intent.id)

app.register_async_effect("notify", send)
# intent_id was obtained from an already committed synchronous action.
result = await app.dispatch_async(intent_id)
```

The example assumes an async host and an application-specific client. Neither method creates a background task, worker or event loop. No timeline lock or SQLite transaction is held across the handler await. Claim and completion themselves are synchronous and can block the event loop. Ordinary business actions, model validators, lifecycle resources and correction policies remain synchronous. Awaiting inside a temporal transaction is unsupported; do not pass an active transaction or thread-owned resource to another task or thread.

- Handler returns normally: record succeeded. The return value is not a receipt. Nested awaitables are rejected.
- Timeout, exception or cancellation after claim: attempt to persist uncertain and propagate the original failure. If persistence also fails, the async method raises a BaseExceptionGroup with both failures. Reopen persistent storage to inspect ambiguous local writes.
- Hard process interruption can leave running; neither running nor uncertain can be redispatched. A normal handler return and persisted succeeded do not guarantee remote settlement or exactly-once execution.
- Record independently obtained, validated and correlated receipt evidence through an explicit versioned synchronous business action. No automatic receipt persistence or status reset. Repeated application request keys should be checked for conflicting input as well as duplicate identity.
- A host can offload an entire compatible synchronous operation to its own bounded worker. Cancelling the asynchronous waiter does not stop a running worker, undo a commit or cancel an external effect. Drain or observe outstanding workers before shutdown; do not infer failure or blindly retry.
- Replay, simulation, correction and inspection do not implicitly perform external I/O through this API. Arbitrary trusted callback code is not sandboxed. Experimental format-2 execution still disallows effects.

No public async action/transaction, async scheduler/lifecycle, production ASGI adapter, automatic retry, distributed worker, or provider verification is added by DX05.
