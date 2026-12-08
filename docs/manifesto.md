# RTNQ manifesto and design principles

Status: approved direction; detailed semantics remain proposals.

## Purpose

Applications should be able to reason about time without requiring every developer to build a custom temporal infrastructure. RTNQ aims to make ordinary application development simple while enabling history, replay, scenarios and controlled corrections for selected state.

## Principles

1. **Time-native, not time-mandatory.** Ordinary variables and non-temporal models remain available. Temporal tracking is opt-in.
2. **Write once, execute across time.** Reuse supported deterministic business logic across live execution, replay, simulation and correction planning.
3. **Simple by default.** Infer types from values, generate constructors, avoid unnecessary classes and boilerplate. Explicit schema annotations are optional.
4. **Python-compatible.** Begin with valid Python syntax; allow ordinary libraries outside the controlled temporal boundary. Do not claim arbitrary library calls are replayable or sandboxed.
5. **Explicit effects.** External writes require a controlled effect boundary. Speculative computation must not dispatch real effects through that boundary.
6. **Honest guarantees.** Distinguish recorded history, reconstructed history, hypothetical outcomes and unknown external behavior.
7. **Auditability with privacy.** Record only selected necessary data. Retention and erasure requirements must be designed explicitly, not defeated by an immutable-history slogan.
8. **Progressive complexity.** Advanced capabilities should be opt-in and explained with examples.
9. **Learnable and composable.** Prefer consistent APIs across projects; document extension points and failure semantics.

## Non-goals

RTNQ is not a general-purpose simulator of the real world, an automatic inverse for arbitrary Python functions, an AI code generator, or a security sandbox for untrusted Python code. No claim of market adoption or unique invention follows from this design.
