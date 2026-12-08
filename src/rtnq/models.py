"""Declarative models with inferred default types and no required classes."""

from keyword import iskeyword
from types import MappingProxyType

from .timeline import ValidationError, _clone, _name
from .derived import Derived, _Evaluation
from .validation import _Field, _check_validator, _validate


def _field_name(name):
    if (not name.isidentifier() or iskeyword(name) or name.startswith("_")
            or name in {"id", "to_dict"}):
        raise ValidationError(f"Reserved or invalid model field: {name!r}")


class Model:
    """A callable model definition with optional strict inferred types."""

    __slots__ = ("_name", "_defaults", "_derived", "_validators", "_sealed", "_strict", "_field_rules", "_version")

    def __init__(self, name, /, **defaults):
        object.__setattr__(self, "_name", _name(name, "Model name"))
        for field in defaults:
            _field_name(field)
        rules = {key: value for key, value in defaults.items() if isinstance(value, _Field)}
        stored = {key: value.default if isinstance(value, _Field) else value
                  for key, value in defaults.items() if not isinstance(value, Derived)}
        object.__setattr__(self, "_field_rules", MappingProxyType(rules))
        computed = {key: value for key, value in defaults.items() if isinstance(value, Derived)}
        object.__setattr__(self, "_defaults", _clone(stored))
        object.__setattr__(self, "_derived", MappingProxyType(computed))
        object.__setattr__(self, "_validators", ())
        object.__setattr__(self, "_sealed", False)
        object.__setattr__(self, "_strict", False)
        object.__setattr__(self, "_version", None)

    def __setattr__(self, name, value):
        raise AttributeError("Model definitions are read-only")

    def __delattr__(self, name):
        raise AttributeError("Model definitions are read-only")

    @property
    def name(self):
        return self._name

    @property
    def model_version(self):
        """Explicit application model identity; None means unversioned."""
        return self._version

    def version(self, version, /):
        """Declare an explicit model version before first use."""
        if self._sealed:
            raise ValidationError("Configure model version before using the model")
        version = _name(version, "Model version")
        if self._version is not None and self._version != version:
            raise ValidationError("Model version is already assigned")
        object.__setattr__(self, "_version", version)
        return self

    @property
    def defaults(self):
        return MappingProxyType(_clone(self._defaults))

    @property
    def field_types(self):
        return MappingProxyType({
            **{key: None if value is None else type(value)
               for key, value in self._defaults.items()},
            **{key: None for key in self._derived},
        })

    @property
    def derived_fields(self):
        return tuple(self._derived)

    @property
    def strict_types(self):
        """Whether stored non-None defaults enforce exact inferred types."""
        return self._strict

    def strict(self):
        """Opt in before first use; preserve all possible stored field names."""
        if self._sealed:
            raise ValidationError("Configure strict types before using the model")
        object.__setattr__(self, "_strict", True)
        return self

    def validate(self, callback, /):
        """Register a rule before first use of the model definition."""
        if self._sealed:
            raise ValidationError("Register validators before using the model")
        _check_validator(callback)
        object.__setattr__(self, "_validators", (*self._validators, callback))
        return callback

    def _seal(self):
        object.__setattr__(self, "_sealed", True)

    def _validate_record(self, record):
        self._check_record(record)
        _validate(self, record.fields, record.id)

    def _check_fields(self, fields):
        computed = fields.keys() & self._derived.keys()
        if computed:
            raise ValidationError(f"Derived fields are read-only: {', '.join(sorted(computed))}")
        unknown = fields.keys() - self._defaults.keys()
        if unknown:
            raise ValidationError(f"Unknown fields for {self.name}: {', '.join(sorted(unknown))}")

    def _values(self, fields):
        self._check_fields(fields)
        return _clone({**self._defaults, **fields})

    def _check_record(self, record):
        if record.model != self.name or record.fields.keys() != self._defaults.keys():
            raise ValidationError(f"Record {record.id} does not match model {self.name}")

    def __call__(self, /, **fields):
        """Create a standalone, untracked model instance."""
        self._seal()
        values = self._values(fields)
        _validate(self, values)
        return ModelInstance(self, data=values)


def model(name, /, **defaults):
    return Model(name, **defaults)


class ModelInstance:
    """Attribute-based local value or reference bound to one explicit view."""

    __slots__ = ("_definition", "_view", "_id", "_data")

    def __init__(self, definition, *, view=None, record_id=None, data=None):
        object.__setattr__(self, "_definition", definition)
        object.__setattr__(self, "_view", view)
        object.__setattr__(self, "_id", record_id)
        object.__setattr__(self, "_data", data)

    @property
    def id(self):
        return self._id

    def _stored_values(self):
        if self._view is None:
            return _clone(self._data)
        return self._view._read(self._definition, self._id).fields

    def to_dict(self, *, include_derived=False):
        values = self._stored_values()
        if include_derived:
            evaluation = _Evaluation(self._definition, values, self._id)
            values.update({key: evaluation.get(key) for key in self._definition._derived})
        return values

    def __getattr__(self, name):
        if name in self._definition._defaults:
            if self._view is None:
                return _clone(self._data[name])
            return self._view._read_field(self._definition, self._id, name)
        if name in self._definition._derived:
            return _Evaluation(self._definition, self._stored_values(), self._id).get(name)
        raise AttributeError(f"{self._definition.name} has no field {name!r}")

    def __setattr__(self, name, value):
        if name in self._definition._derived:
            raise AttributeError(f"Derived field {name!r} is read-only")
        if name not in self._definition._defaults:
            raise AttributeError(f"{self._definition.name} has no writable field {name!r}")
        value = _clone(value)
        if self._view is None:
            candidate = {**self._data, name: value}
            _validate(self._definition, candidate)
            self._data[name] = value
        else:
            self._view._update(self._definition, self._id, {name: value})

    def __delattr__(self, name):
        raise AttributeError("Model fields cannot be deleted; delete the record instead")
