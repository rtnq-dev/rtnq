"""Read-only application schema descriptors and explicitly declared provenance.

No registration, callback execution, storage enrollment or migration occurs here.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from bisect import bisect_right
from types import MappingProxyType

from .models import Model
from .replay import ActionRef
from .timeline import HistoryUnavailable, Snapshot, ValidationError, _name


class SchemaMismatch(ValidationError):
    """Declared schema or executable manifest descriptors differ."""


def _managed_descriptor(value):
    # Distinguish exact managed types, preserve map insertion order observable
    # by Python callbacks, and preserve signed zero/exact finite float values.
    kind = type(value)
    if kind is dict:
        return {"type": "dict", "entries": [[key, _managed_descriptor(item)]
                                           for key, item in value.items()]}
    if kind is list:
        return {"type": "list", "items": [_managed_descriptor(item) for item in value]}
    if kind is float:
        return {"type": "float", "hex": value.hex()}
    return {"type": kind.__name__, "value": value}


def describe_model(definition, /):
    """Capture a detached declarative descriptor, not executable code."""
    if not isinstance(definition, Model):
        raise ValidationError("Expected a model definition")
    fields = []
    for name, value in definition.defaults.items():
        rule = definition._field_rules.get(name)
        constraints = None
        if rule is not None:
            constraints = {
                "nonempty": rule.nonempty, "unique": rule.unique,
                "references": rule.references,
                "min": _managed_descriptor(rule.min),
                "max": _managed_descriptor(rule.max),
                "choices": None if rule.choices is None else [
                    _managed_descriptor(value) for value in rule.choices
                ],
            }
        fields.append({"name": name, "default": _managed_descriptor(value),
                       "inferred_type": None if value is None else type(value).__name__,
                       "constraints": constraints})
    return {"name": definition.name, "version": definition.model_version,
            "strict_types": definition.strict_types, "fields": fields,
            "derived_fields": list(definition.derived_fields),
            "validator_count": len(definition._validators)}


def _canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


@dataclass(frozen=True, slots=True, init=False)
class SchemaManifest:
    """Immutable snapshot of declared identities, not a code attestation.

    All callbacks and their dependency/environment identity remain the
    responsibility of the caller-supplied build identifier.
    """
    _schema_bytes: bytes
    _manifest_bytes: bytes

    def __init__(self, /, *definitions, build_id, actions=(), policies=()):
        build_id = _name(build_id, "Build identity")
        if not definitions:
            raise ValidationError("Expected at least one versioned model")
        models = {}
        for definition in definitions:
            descriptor = describe_model(definition)
            name = descriptor["name"]
            if descriptor["version"] is None:
                raise ValidationError(f"Model {name} requires an explicit version")
            if name in models:
                raise ValidationError(f"Duplicate manifest model: {name}")
            models[name] = descriptor
        for descriptor in models.values():
            for field in descriptor["fields"]:
                rule = field["constraints"]
                if rule is not None and rule["references"] is not None and rule["references"] not in models:
                    raise ValidationError(f"Missing manifest model: {rule['references']}")

        if type(actions) not in (tuple, list) or any(type(ref) is not ActionRef for ref in actions):
            raise ValidationError("Manifest actions require a list or tuple of ActionRef values")
        action_ids = [(ref.name, ref.version) for ref in actions]
        if len(set(action_ids)) != len(action_ids):
            raise ValidationError("Duplicate manifest action")

        if type(policies) not in (tuple, list):
            raise ValidationError("Manifest policies require a list or tuple of (name, version) pairs")
        policy_ids = []
        for pair in policies:
            if type(pair) not in (tuple, list) or len(pair) != 2:
                raise ValidationError("Manifest policies require (name, version) pairs")
            policy_ids.append((_name(pair[0], "Policy name"), _name(pair[1], "Policy version")))
        if len(set(policy_ids)) != len(policy_ids):
            raise ValidationError("Duplicate manifest policy")

        schema = {"descriptor_format": 1, "models": [models[name] for name in sorted(models)]}
        manifest = {"schema": schema, "build_id": build_id,
                    "actions": [{"name": name, "version": version}
                                for name, version in sorted(action_ids)],
                    # Policy invocation order can affect behavior; retain it.
                    "policies": [{"name": name, "version": version} for name, version in policy_ids]}
        object.__setattr__(self, "_schema_bytes", _canonical(schema))
        object.__setattr__(self, "_manifest_bytes", _canonical(manifest))

    @property
    def descriptor(self):
        """Detached JSON-compatible descriptor; modifying it cannot alter identity."""
        return json.loads(self._manifest_bytes)

    @property
    def schema_digest(self):
        return sha256(self._schema_bytes).hexdigest()

    @property
    def digest(self):
        return sha256(self._manifest_bytes).hexdigest()

    def canonical_bytes(self):
        return self._manifest_bytes

    def require_match(self, other, /):
        """Require exact descriptor equality, not migration or code compatibility."""
        if type(other) is not SchemaManifest:
            raise ValidationError("Expected a SchemaManifest")
        if self._schema_bytes != other._schema_bytes:
            raise SchemaMismatch("Declared model schema differs")
        if self._manifest_bytes != other._manifest_bytes:
            raise SchemaMismatch("Declared executable manifest differs")


class SchemaUnavailable(HistoryUnavailable):
    """The selected revision lacks a supplied compatible schema binding."""


@dataclass(frozen=True, slots=True)
class _SchemaEpoch:
    start_revision: int
    manifest: SchemaManifest
    _definitions: object

    @property
    def definitions(self):
        if self._definitions is None:
            raise SchemaUnavailable(
                f"Schema definitions unavailable for epoch starting at revision {self.start_revision}"
            )
        return self._definitions


class _SchemaCatalog:
    """Internal revision resolver; not a persisted or active App registry.

    Entries are (start_revision, manifest, definitions-or-None). Callers
    supply trusted definitions for each epoch, independently of recorded
    descriptor identity. None preserves the boundary with unavailable code.
    """
    __slots__ = ("_epochs", "_starts")

    def __init__(self, entries):
        epochs, starts, seen_models, to_seal = [], [], {}, []
        for start, manifest, definitions in entries:
            if (type(start) is not int or start < 0
                    or (not starts and start != 0)
                    or (starts and start <= starts[-1])):
                raise ValidationError("Schema epochs must start at zero and increase strictly")
            if type(manifest) is not SchemaManifest:
                raise ValidationError("Schema epoch requires a SchemaManifest")
            data = manifest.descriptor
            for model_data in data["schema"]["models"]:
                key = (model_data["name"], model_data["version"])
                encoded = _canonical(model_data)
                if key in seen_models and seen_models[key] != encoded:
                    raise SchemaMismatch(f"Conflicting descriptor for model {key[0]}@{key[1]}")
                seen_models[key] = encoded
            binding = None
            if definitions is not None:
                definitions = tuple(definitions)
                candidate = SchemaManifest(
                    *definitions, build_id=data["build_id"],
                    actions=[ActionRef(a["name"], a["version"]) for a in data["actions"]],
                    policies=[(p["name"], p["version"]) for p in data["policies"]],
                )
                manifest.require_match(candidate)
                binding = MappingProxyType({d.name: d for d in definitions})
                to_seal.extend(definitions)
            starts.append(start)
            epochs.append(_SchemaEpoch(start, manifest, binding))
        if not epochs:
            raise ValidationError("Schema catalog requires at least one epoch")
        # Seal only once every supplied descriptor and boundary has passed.
        # Trusted callers must not configure these definitions concurrently.
        for definition in to_seal:
            definition._seal()
        self._epochs = tuple(epochs)
        self._starts = tuple(starts)

    def at(self, revision):
        if type(revision) is not int or revision < 0:
            raise HistoryUnavailable(f"Invalid schema revision: {revision!r}")
        return self._epochs[bisect_right(self._starts, revision) - 1]

    def view(self, snapshot):
        """Bind a raw committed snapshot to exactly its supplied epoch."""
        from .app import ModelView

        if not isinstance(snapshot, Snapshot):
            raise ValidationError("Schema catalog requires a committed snapshot")
        definitions = self.at(snapshot.revision).definitions
        for record in snapshot._record_refs():
            definition = definitions.get(record.model)
            if definition is None:
                raise SchemaMismatch(f"Model {record.model} is absent from selected epoch")
            definition._check_record(record)
        return ModelView(snapshot, definitions, readonly=True)
