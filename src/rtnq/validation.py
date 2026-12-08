"""Explicit synchronous record invariants."""

from dataclasses import dataclass
from inspect import isawaitable, iscoroutine, iscoroutinefunction

from .derived import _Evaluation
from .timeline import ValidationError, _clone, _name


class RuleViolation(ValidationError):
    """A declared business invariant failed."""


def require(condition, message="Business rule violated"):
    """Raise RuleViolation unless an exact boolean condition is true."""
    if type(condition) is not bool:
        raise ValidationError("require() expects a bool condition")
    if type(message) is not str or not message.strip():
        raise ValidationError("Rule message must be a nonempty string")
    if not condition:
        raise RuleViolation(message)


@dataclass(frozen=True)
class _Field:
    default: object
    nonempty: bool
    min: int | float | None
    max: int | float | None
    choices: tuple | None
    unique: bool
    references: str | None

    def check(self, value, label):
        if self.unique and type(value) not in (type(None), bool, int, float, str):
            raise RuleViolation(f"{label} requires a scalar unique value")
        if self.references is not None and value is not None and not (
            type(value) is str and bool(value.strip())
        ):
            raise RuleViolation(f"{label} requires a record ID or None")
        if self.nonempty and not (type(value) is str and bool(value.strip())):
            raise RuleViolation(f"{label} must be nonempty text")
        if self.min is not None or self.max is not None:
            if type(value) not in (int, float):
                raise RuleViolation(f"{label} requires a number")
            if self.min is not None and value < self.min:
                raise RuleViolation(f"{label} is below minimum")
            if self.max is not None and value > self.max:
                raise RuleViolation(f"{label} is above maximum")
        if self.choices is not None and not any(
            type(value) is type(choice) and value == choice for choice in self.choices
        ):
            raise RuleViolation(f"{label} is not an allowed choice")


def field(default, /, *, nonempty=False, min=None, max=None, choices=None,
          unique=False, references=None):
    """Declare a stored default with optional local and application constraints."""
    if type(unique) is not bool:
        raise ValidationError("unique must be a bool")
    if references is not None:
        _name(references, "Referenced model name")
    if type(nonempty) is not bool:
        raise ValidationError("nonempty must be a bool")
    for bound in (min, max):
        if bound is not None:
            if type(bound) not in (int, float):
                raise ValidationError("Field bounds must be numbers")
            _clone(bound)
    if min is not None and max is not None and min > max:
        raise ValidationError("Field minimum exceeds maximum")
    if choices is not None:
        if type(choices) not in (list, tuple) or not choices:
            raise ValidationError("Field choices require a nonempty list or tuple")
        if any(type(choice) not in (type(None), bool, int, float, str) for choice in choices):
            raise ValidationError("Field choices must be scalar managed values")
        choices = tuple(_clone(choice) for choice in choices)
    return _Field(_clone(default), nonempty, min, max, choices, unique, references)


def _check_validator(callback):
    if not callable(callback) or iscoroutinefunction(callback):
        raise ValidationError("Validators must be synchronous callables")


def _validate(definition, data, record_id=None):
    if definition.strict_types:
        for field, default in definition._defaults.items():
            if default is not None and type(data[field]) is not type(default):
                raise RuleViolation(
                    f"{definition.name}.{field} requires {type(default).__name__}"
                )
    for name, rules in definition._field_rules.items():
        rules.check(data[name], f"{definition.name}.{name}")
    if not definition._validators:
        return
    view = _Evaluation(definition, data, record_id).view
    for callback in definition._validators:
        result = callback(view)
        if isawaitable(result):
            if iscoroutine(result):
                result.close()
            raise ValidationError("Asynchronous validators are unsupported")
        if result is not None:
            raise ValidationError("Validators must return None; use require() to declare rules")


def _validate_relationships(definitions, records):
    """Check uniqueness and references against the final staged projection.

    Internal read-only operation: no callbacks or mutation, no extra snapshot.
    Unregistered models have no declared constraints; targets must be registered.
    """
    rules = {
        definition.name: (definition, tuple(
            (name, rule) for name, rule in definition._field_rules.items()
            if rule.unique or rule.references is not None
        ))
        for definition in definitions.values()
        if any(rule.unique or rule.references is not None
               for rule in definition._field_rules.values())
    }
    if not rules:
        return
    seen = {}
    for record in records.values():
        entry = rules.get(record.model)
        if entry is None:
            continue
        definition, fields = entry
        definition._check_record(record)
        for name, rule in fields:
            value = record.fields[name]
            label = f"{record.model}.{name}"
            if value is None:
                continue
            if rule.unique:
                if type(value) not in (bool, int, float, str):
                    raise RuleViolation(f"{label} requires a scalar unique value")
                key = (record.model, name, type(value), value)
                if key in seen:
                    raise RuleViolation(f"{label} must be unique")
                seen[key] = record.id
            if rule.references is not None:
                if type(value) is not str or not value.strip():
                    raise RuleViolation(f"{label} requires a record ID or None")
                target = records.get(value)
                if target is None or target.model != rule.references:
                    raise RuleViolation(f"{label} must reference an existing {rule.references}")
