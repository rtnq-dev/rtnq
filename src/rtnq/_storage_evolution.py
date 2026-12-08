"""Experimental enrollment/inspection primitives; NOT a public upgrade API.

Format 2 is intentionally quarantined from App and Timeline until epoch-bound
execution is implemented. Use only disposable verified backups in tests.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

from .schema import SchemaManifest
from .storage import SQLiteStore, StorageError, _APP_ID
from .timeline import Change, Commit, Record, Snapshot, TransactionError, ValidationError, _clone, _name, _utc
from .models import model
from .derived import derived
from .validation import field, _validate_relationships
from .replay import ActionRef

_ENROLL = "schema.enroll"
_FORMAT = 2
_MAX_MANIFEST = 256 * 1024


def _managed(data):
    kind = data["type"]
    if kind == "list":
        return [_managed(item) for item in data["items"]]
    if kind == "dict":
        return {key: _managed(item) for key, item in data["entries"]}
    if kind == "float":
        return float.fromhex(data["hex"])
    return data["value"]


def _never_execute(row):
    raise AssertionError("Descriptor-only placeholder is not executable")


def _parse_manifest(payload, digest):
    """Validate canonical descriptor bytes without loading any application code."""
    try:
        if type(payload) is not str or len(payload) > _MAX_MANIFEST:
            raise ValueError("Manifest exceeds size budget or is not text")
        encoded = payload.encode("ascii")
        if type(digest) is not str or sha256(encoded).hexdigest() != digest:
            raise ValueError("Manifest digest mismatch")
        data = json.loads(encoded)
        schema = data["schema"]
        if type(schema["descriptor_format"]) is not int or schema["descriptor_format"] != 1:
            raise ValueError("Unsupported descriptor format")
        definitions = []
        # Reconstruct declarative descriptors only; placeholder callbacks are
        # never registered or executed. Exact round trip rejects extra fields,
        # duplicate keys, invalid tags, noncanonical order, and bad constraints.
        for item in schema["models"]:
            fields = {}
            for entry in item["fields"]:
                default = _managed(entry["default"])
                rule = entry["constraints"]
                if rule is not None:
                    default = field(default, nonempty=rule["nonempty"],
                                    unique=rule["unique"], references=rule["references"],
                                    min=_managed(rule["min"]), max=_managed(rule["max"]),
                                    choices=None if rule["choices"] is None else
                                    [_managed(v) for v in rule["choices"]])
                fields[entry["name"]] = default
            for name in item["derived_fields"]:
                fields[name] = derived(_never_execute)
            definition = model(item["name"], **fields).version(item["version"])
            if item["strict_types"] is True:
                definition.strict()
            count = item["validator_count"]
            if type(count) is not int or not 0 <= count <= 1024:
                raise ValueError("Invalid validator count")
            for _ in range(count):
                definition.validate(_never_execute)
            definitions.append(definition)
        rebuilt = SchemaManifest(
            *definitions, build_id=data["build_id"],
            actions=[ActionRef(a["name"], a["version"]) for a in data["actions"]],
            policies=[(p["name"], p["version"]) for p in data["policies"]],
        )
        if rebuilt.canonical_bytes() != encoded:
            raise ValueError("Noncanonical or malformed manifest")
        return data
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            ValidationError) as exc:
        raise StorageError("Invalid schema enrollment manifest") from exc


def _enroll(app, manifest, *, reason, actor):
    """Internal single-epoch experiment; invalidate the old handle on success.

    Caller must use a disposable, backed-up database with writers/dispatchers
    stopped. No public runtime can open the upgraded file for execution yet.
    """
    live = app.timeline
    store = live._storage
    if store is None or type(manifest) is not SchemaManifest:
        raise ValidationError("Enrollment requires SQLite and a SchemaManifest")
    reason, actor = _name(reason, "Reason"), _name(actor, "Actor")
    with live._lock:
        if live._active or live._scenario_active:
            raise TransactionError("Enrollment requires an idle timeline")
        head = live.revision
        if any(c.action_id.startswith("schema.") for c in live._commits):
            raise StorageError("Reserved schema action already exists in legacy history")
        data = manifest.descriptor
        candidate = SchemaManifest(
            *app._definitions.values(), build_id=data["build_id"],
            actions=[ActionRef(name, version) for name, version in app._actions],
            policies=app._declared_policy_ids(),
        )
        manifest.require_match(candidate)
        if any(item.status == "active" for item in app.schedules()):
            raise StorageError("Active schedules block enrollment")
        payload = manifest.canonical_bytes().decode("ascii")
        _parse_manifest(payload, manifest.digest)
        live._active = True
        try:
            for record in live.at().all():
                definition = app._definitions.get(record.model)
                if definition is None:
                    raise ValidationError(f"Unregistered model {record.model}")
                definition._validate_record(record)
            app._validate_state(live._records)
            stamp = _utc(live._clock())
            if live._commits and stamp < live._commits[-1].recorded_at:
                raise ValidationError("Recorded clock moved backwards")
            commit = Commit(str(uuid4()), live.id, head + 1, head, stamp, stamp,
                            _ENROLL, "1", 1, {
                                "manifest": payload, "digest": manifest.digest,
                                "epoch_start_revision": 0,
                                "legacy_through_revision": head,
                                "legacy_provenance": "unverified",
                                "reason": reason, "actor": actor,
                            }, ())
            body = store._encode(commit)
            with store._connection(write=True) as db:
                store._check_head(db, head)
                if db.execute("SELECT 1 FROM effects WHERE status != 'succeeded' LIMIT 1").fetchone():
                    raise StorageError("Unresolved effects block enrollment")
                db.execute("INSERT INTO commits VALUES (?, ?, ?)",
                           (commit.revision, commit.commit_id, body))
                db.execute(f"PRAGMA user_version = {_FORMAT}")
            # Do not publish a writable upgraded runtime. The old handle is
            # deliberately stale/fenced; cached reads are still legacy data.
            return commit.revision
        finally:
            live._active = False


class _ReadOnlyStore(SQLiteStore):
    """Reuse strict journal decoding through a physically read-only connection."""
    def __init__(self, path):
        self.path = Path(path).resolve()
        with self._connection(initialize=True) as db:
            row = db.execute("SELECT timeline_id FROM metadata WHERE id=1").fetchone()
            if row is None or type(row[0]) is not str or not row[0]:
                raise StorageError("Missing timeline identity")
            self.timeline_id = row[0]

    @contextmanager
    def _connection(self, *, write=False, initialize=False, create=False):
        if write or create:
            raise StorageError("Enrolled inspection is read-only")
        db = None
        try:
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True,
                                 timeout=5, isolation_level=None)
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if (db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
                    or db.execute("PRAGMA user_version").fetchone()[0] != _FORMAT):
                raise StorageError("Expected enrolled format 2")
            if not initialize:
                row = db.execute("SELECT timeline_id FROM metadata WHERE id=1").fetchone()
                if row != (self.timeline_id,):
                    raise StorageError("Database timeline identity changed")
            yield db
            db.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"SQLite inspection failed: {exc}") from exc
        finally:
            if db is not None:
                db.close()


def _check_shapes(records, manifest):
    fields = {m["name"]: {f["name"] for f in m["fields"]}
              for m in manifest["schema"]["models"]}
    for record in records.values():
        if fields.get(record.model) != record.fields.keys():
            raise StorageError("Record shape differs from selected manifest")


def _additive_delta(source, destination):
    """One appended stored field on one model; no other declared schema change."""
    from .schema import _canonical
    old = {m["name"]: m for m in source["schema"]["models"]}
    new = {m["name"]: m for m in destination["schema"]["models"]}
    if old.keys() != new.keys():
        raise StorageError("Unsupported migration of model set")
    if _canonical(source["policies"]) != _canonical(destination["policies"]):
        raise StorageError("Migration cannot change the declared correction policy catalog")
    if _canonical(source["actions"]) != _canonical(destination["actions"]):
        raise StorageError("Action catalog changes require epoch-bound execution support")
    changed = [name for name in old if _canonical(old[name]) != _canonical(new[name])]
    if len(changed) != 1:
        raise StorageError("Migration requires exactly one changed model")
    name = changed[0]
    before, after = old[name], new[name]
    if before["version"] == after["version"]:
        raise StorageError("Migration requires a different model version")
    if (_canonical({k:v for k,v in before.items() if k not in ("version", "fields")})
            != _canonical({k:v for k,v in after.items() if k not in ("version", "fields")})
            or len(after["fields"]) != len(before["fields"]) + 1
            or _canonical(after["fields"][:-1]) != _canonical(before["fields"])):
        raise StorageError("Only one appended stored field is supported")
    added = after["fields"][-1]
    return name, added["name"], _managed(added["default"])


def _check_epoch_scenario(commit, current, epoch):
    from dataclasses import replace
    from .correction import _scenario_trace, _diff
    from .scenario import _same_value
    from dataclasses import asdict

    _, digest, descriptor = epoch
    data = commit.inputs
    try:
        if commit.action_version != "1" or data.get("epoch_digest") != digest:
            raise ValueError("Wrong scenario epoch")
        trace = _scenario_trace(replace(commit, inputs={
            k: v for k, v in data.items() if k != "epoch_digest"
        }))
        declared = {(a["name"], a["version"]) for a in descriptor["actions"]}
        staged = dict(current)
        for step in trace:
            if (step.action_id[len("action:"):], step.action_version) not in declared:
                raise ValueError("Undeclared scenario action")
            for change in step.changes:
                rid, record = change.record_id, change.record
                old = staged.get(rid)
                if change.kind == "delete" and old is not None:
                    del staged[rid]
                elif (change.kind == "create" and old is None
                      and record.id == rid):
                    staged[rid] = record
                elif (change.kind == "update" and old is not None
                      and record.id == rid and old.model == record.model):
                    staged[rid] = record
                else:
                    raise ValueError("Invalid scenario change")
            _check_shapes(staged, descriptor)
        created, updated, deleted = _diff(Snapshot(0, current), Snapshot(0, staged))
        expected = tuple(
            [Change("delete", item.record_id, None) for item in deleted]
            + [Change("create", item.record_id, item.after) for item in created]
            + [Change("update", item.record_id, item.after) for item in updated]
        )
        if not _same_value([asdict(c) for c in expected],
                           [asdict(c) for c in commit.changes]):
            raise ValueError("Scenario trace does not match net post-images")
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            ValidationError) as exc:
        raise StorageError("Invalid epoch scenario event") from exc


def _check_epoch_correction(commit, commits, epoch, enrollment):
    """Validate structural provenance; executable verification is a separate step."""
    start, digest, descriptor = epoch
    data = commit.inputs
    if (commit.action_version != "1" or commit.effect_intents
            or data.keys() != {"correction_id", "target_revision", "target_commit_id",
                               "base_revision", "record_id", "model", "changes",
                               "reason", "actor", "replayed_revisions", "epoch_digest"}
            or data["epoch_digest"] != digest
            or type(data["target_revision"]) is not int
            or not max(start, enrollment) < data["target_revision"] <= commit.parent_revision
            or type(data["base_revision"]) is not int
            or data["base_revision"] != commit.parent_revision
            or type(data["changes"]) is not dict or not data["changes"]
            or any(type(data[k]) is not str or not data[k].strip()
                   for k in ("correction_id", "target_commit_id", "record_id",
                             "model", "reason", "actor"))
            or type(data["replayed_revisions"]) is not list
            or any(type(r) is not int for r in data["replayed_revisions"])
            or data["replayed_revisions"] != list(range(data["target_revision"] + 1,
                                                        commit.revision))):
        raise StorageError("Invalid epoch correction provenance")
    target = commits[data["target_revision"] - 1]
    selected = next((m for m in descriptor["schema"]["models"]
                     if m["name"] == data["model"]), None)
    if (selected is None
            or not data["changes"].keys() <= {f["name"] for f in selected["fields"]}
            or target.commit_id != data["target_commit_id"]):
        raise StorageError("Invalid epoch correction target")
    for step in commits[data["target_revision"] - 1:commit.parent_revision]:
        if (not step.action_id.startswith("action:") or step.effect_intents
                or step.inputs.get("epoch_digest") != digest):
            raise StorageError("Unsupported epoch correction suffix")
    ids = [change.record_id for change in commit.changes]
    if len(ids) != len(set(ids)):
        raise StorageError("Duplicate correction post-image")


def _inspect_epochs(path):
    """Validate enrollment, additive migrations and restricted epoch actions."""
    from .schema import _canonical, _managed_descriptor

    store = _ReadOnlyStore(path)
    commits, records = store.load()
    current, manifests, enrollment, seen_models = {}, [], None, {}
    for commit in commits:
        data = commit.inputs
        if enrollment is None:
            if commit.action_id == _ENROLL:
                if (commit.action_version != "1" or commit.changes or commit.effect_intents
                        or data.keys() != {"manifest", "digest", "epoch_start_revision",
                                           "legacy_through_revision", "legacy_provenance", "reason", "actor"}
                        or type(data["epoch_start_revision"]) is not int
                        or data["epoch_start_revision"] != 0
                        or type(data["legacy_through_revision"]) is not int
                        or data["legacy_through_revision"] != commit.parent_revision
                        or data["legacy_provenance"] != "unverified"
                        or any(type(data[k]) is not str or not data[k].strip() for k in ("reason", "actor"))):
                    raise StorageError("Invalid enrollment event")
                manifest = _parse_manifest(data["manifest"], data["digest"])
                _check_shapes(current, manifest)
                enrollment = commit.revision
                manifests.append((0, data["digest"], manifest))
                for m in manifest["schema"]["models"]:
                    seen_models[m["name"], m["version"]] = _canonical(m)
                continue
            if commit.action_id.startswith("schema."):
                raise StorageError("Unexpected legacy schema event")
        elif commit.action_id.startswith("action:"):
            # Ordinary format-2 actions must declare the exact active manifest.
            # Effects, schedules and generic manual commits remain quarantined.
            declared = {(a["name"], a["version"]) for a in manifests[-1][2]["actions"]}
            if (commit.effect_intents
                    or data.keys() != {"arguments", "result", "epoch_digest"}
                    or type(data["arguments"]) is not dict
                    or data["epoch_digest"] != manifests[-1][1]
                    or (commit.action_id[len("action:"):], commit.action_version) not in declared):
                raise StorageError("Invalid or unsupported epoch action")
        elif commit.action_id == "scenario.commit":
            _check_epoch_scenario(commit, current, manifests[-1])
        elif commit.action_id == "correction.apply":
            _check_epoch_correction(commit, commits, manifests[-1], enrollment)
        else:
            if (commit.action_id != "schema.migrate" or commit.action_version != "1"
                    or commit.effect_intents
                    or data.keys() != {"manifest", "digest", "source_digest", "model", "field",
                                       "epoch_start_revision", "reason", "actor"}
                    or type(data["epoch_start_revision"]) is not int
                    or data["epoch_start_revision"] != commit.revision
                    or data["source_digest"] != manifests[-1][1]
                    or any(type(data[k]) is not str or not data[k].strip() for k in ("reason", "actor"))):
                raise StorageError("Invalid or unsupported migration event")
            manifest = _parse_manifest(data["manifest"], data["digest"])
            name, key, default = _additive_delta(manifests[-1][2], manifest)
            if (data["model"], data["field"]) != (name, key):
                raise StorageError("Migration field metadata mismatch")
            expected = {rid: r for rid, r in current.items() if r.model == name}
            if len(commit.changes) != len(expected):
                raise StorageError("Migration must update every affected record exactly once")
            for change in commit.changes:
                old = expected.pop(change.record_id, None)
                if (old is None or change.kind != "update" or change.record.model != name
                        or _canonical(_managed_descriptor(change.record.fields))
                        != _canonical(_managed_descriptor({**old.fields, key: default}))):
                    raise StorageError("Invalid additive migration post-image")
            for m in manifest["schema"]["models"]:
                identity = m["name"], m["version"]
                encoded = _canonical(m)
                if identity in seen_models and seen_models[identity] != encoded:
                    raise StorageError("Conflicting model version descriptor")
                seen_models[identity] = encoded
            manifests.append((commit.revision, data["digest"], manifest))
        for change in commit.changes:
            if change.kind == "delete":
                del current[change.record_id]
            else:
                current[change.record_id] = change.record
        if enrollment is not None:
            _check_shapes(current, manifests[-1][2])
    if enrollment is None:
        raise StorageError("Missing enrollment event")
    # No new runtime effects can be dispatched in the quarantined format.
    if any(status != "succeeded" for status in store.statuses().values()):
        raise StorageError("Unresolved effects in enrolled history")
    return tuple(commits), Snapshot(commits[-1].revision, records), tuple(manifests)


def _inspect(path):
    """Return raw history, head snapshot and active descriptor without executing code."""
    commits, head, epochs = _inspect_epochs(path)
    return commits, head, epochs[-1][2]


@dataclass(frozen=True, slots=True)
class _MigrationPlan:
    """Immutable descriptor and captured source identity; no mutable preview state."""
    path: Path
    timeline_id: str
    head_revision: int
    head_commit_id: str
    source_digest: str
    destination: SchemaManifest
    definitions: tuple
    model_name: str
    field_name: str
    affected_count: int
    reason: str
    actor: str

    def preview(self):
        commits, snapshot, epochs = _inspect_epochs(self.path)
        return _migration_projection(self, commits, snapshot, epochs)[0]

    def apply(self, *, recorded_at):
        """Only a maintenance operation; never activates an executable runtime."""
        commits, snapshot, epochs = _inspect_epochs(self.path)
        _, changes = _migration_projection(self, commits, snapshot, epochs)
        stamp = _utc(recorded_at)
        if stamp < commits[-1].recorded_at:
            raise ValidationError("Recorded clock moved backwards")
        revision = self.head_revision + 1
        commit = Commit(str(uuid4()), self.timeline_id, revision, self.head_revision,
                        stamp, stamp, "schema.migrate", "1", 1, {
                            "manifest": self.destination.canonical_bytes().decode("ascii"),
                            "digest": self.destination.digest,
                            "source_digest": self.source_digest,
                            "model": self.model_name, "field": self.field_name,
                            "epoch_start_revision": revision,
                            "reason": self.reason, "actor": self.actor,
                        }, changes)
        body = SQLiteStore._encode(commit)
        # Only this narrowly scoped operation can write quarantined format 2.
        # Use the same database identity and exact captured head body as preview.
        db = None
        try:
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                 timeout=5, isolation_level=None)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if (db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
                    or db.execute("PRAGMA user_version").fetchone()[0] != _FORMAT
                    or db.execute("SELECT timeline_id FROM metadata WHERE id=1").fetchone()
                    != (self.timeline_id,)):
                raise StorageError("Database identity or format changed")
            SQLiteStore._check_head(db, self.head_revision)
            row = db.execute("SELECT commit_id, body FROM commits WHERE revision=?",
                             (self.head_revision,)).fetchone()
            if row is None or row[0] != self.head_commit_id or SQLiteStore._decode(row[1]) != commits[-1]:
                raise StorageError("Migration source head changed")
            if db.execute("SELECT 1 FROM effects WHERE status != 'succeeded' LIMIT 1").fetchone():
                raise StorageError("Unresolved effects block migration")
            db.execute("INSERT INTO commits VALUES (?, ?, ?)",
                       (commit.revision, commit.commit_id, body))
            db.commit()
        except sqlite3.Error as exc:
            if db is not None and db.in_transaction:
                db.rollback()
            raise StorageError(f"SQLite migration failed: {exc}") from exc
        except BaseException:
            if db is not None and db.in_transaction:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()
        return revision


def _match_definitions(manifest, definitions):
    data = manifest.descriptor
    candidate = SchemaManifest(
        *definitions, build_id=data["build_id"],
        actions=[ActionRef(a["name"], a["version"]) for a in data["actions"]],
        policies=[(p["name"], p["version"]) for p in data["policies"]],
    )
    manifest.require_match(candidate)
    return {d.name: d for d in definitions}


def _migration_projection(plan, commits, snapshot, epochs):
    from .storage import StorageConflict
    from .schema import _canonical
    if (snapshot.revision != plan.head_revision or commits[-1].commit_id != plan.head_commit_id
            or commits[-1].timeline_id != plan.timeline_id or epochs[-1][1] != plan.source_digest):
        raise StorageConflict("Migration source changed; prepare a new plan")
    destination = _parse_manifest(plan.destination.canonical_bytes().decode("ascii"),
                                  plan.destination.digest)
    name, key, default = _additive_delta(epochs[-1][2], destination)
    if (name, key) != (plan.model_name, plan.field_name):
        raise StorageError("Migration plan does not match destination")
    seen = {(m["name"], m["version"]): _canonical(m)
            for _, _, epoch in epochs for m in epoch["schema"]["models"]}
    for m in destination["schema"]["models"]:
        identity = m["name"], m["version"]
        if identity in seen and seen[identity] != _canonical(m):
            raise StorageError("Conflicting model version descriptor")
    definitions = _match_definitions(plan.destination, plan.definitions)
    records = {r.id: r for r in snapshot.all()}
    changes = []
    for rid in sorted(records):
        old = records[rid]
        if old.model == name:
            record = Record(rid, name, {**old.fields, key: _clone(default)})
            changes.append(Change("update", rid, record))
            records[rid] = record
        # Execute only trusted, supplied destination definitions, never
        # callbacks reconstructed from persisted descriptor metadata.
        definitions[old.model]._validate_record(records[rid])
    if len(changes) != plan.affected_count:
        raise StorageError("Migration affected count changed")
    _validate_relationships(definitions, records)
    # Validate default even for an empty model; constraints on other required
    # fields may deliberately reject their defaults, so check added field only.
    definition = definitions[name]
    rule = definition._field_rules.get(key)
    if rule is not None:
        rule.check(default, f"{name}.{key}")
    return Snapshot(snapshot.revision + 1, records), tuple(changes)


def _prepare_migration(path, destination, /, *definitions, reason, actor):
    """Prepare an internal additive migration against a quarantined backup."""
    if type(destination) is not SchemaManifest:
        raise ValidationError("Migration requires a destination SchemaManifest")
    reason, actor = _name(reason, "Reason"), _name(actor, "Actor")
    path = Path(path).resolve()
    commits, snapshot, epochs = _inspect_epochs(path)
    data = _parse_manifest(destination.canonical_bytes().decode("ascii"), destination.digest)
    name, key, _ = _additive_delta(epochs[-1][2], data)
    _match_definitions(destination, definitions)
    plan = _MigrationPlan(path, commits[-1].timeline_id, snapshot.revision,
                          commits[-1].commit_id, epochs[-1][1], destination,
                          tuple(definitions), name, key,
                          len(snapshot.all(name)), reason, actor)
    # Seal supplied definitions during the first validation and restore unused
    # definitions on failure. Successful plan captures a frozen schema set.
    unsealed = tuple(d for d in definitions if not d._sealed)
    try:
        for definition in definitions:
            definition._seal()
        _migration_projection(plan, commits, snapshot, epochs)
    except BaseException:
        for definition in unsealed:
            object.__setattr__(definition, "_sealed", False)
        raise
    return plan
