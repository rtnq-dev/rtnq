"""Data records for explicit, in-memory effect intent and dispatch tracking."""

from dataclasses import dataclass


@dataclass(frozen=True)
class EffectIntent:
    id: str
    name: str
    payload: dict


@dataclass(frozen=True)
class EffectStatus:
    intent: EffectIntent
    revision: int
    status: str


class EffectDispatchError(RuntimeError):
    """Effect cannot be dispatched in its current state or configuration."""
