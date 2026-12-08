"""SQLite event log and effect status store; standard library only."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path


class StorageError(RuntimeError):
    """Database is unavailable, incompatible, or invalid."""


class StorageConflict(StorageError):
    """This handle's committed snapshot is stale; reopen the timeline."""


_VERSION = 1
_APP_ID = 0x52544E51  # RTNQ


class SQLiteStore:
    """One timeline per file; transactions use optimistic head checks."""

    def __init__(self, database, timeline_id, *, existing=False):
        self.path = Path(database).resolve()
        self.timeline_id = timeline_id
        with self._connection(write=not existing, initialize=True, create=not existing) as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            objects = db.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if not existing and app_id == 0 and version == 0 and not objects:
                db.execute("CREATE TABLE metadata (id INTEGER PRIMARY KEY CHECK(id=1), timeline_id TEXT NOT NULL)")
                db.execute("CREATE TABLE commits (revision INTEGER PRIMARY KEY CHECK(revision>0), commit_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL)")
                db.execute("""CREATE TABLE effects (
                    id TEXT PRIMARY KEY, revision INTEGER NOT NULL REFERENCES commits(revision),
                    status TEXT NOT NULL CHECK(status IN ('pending','running','succeeded','uncertain'))
                )""")
                db.execute("INSERT INTO metadata VALUES (1, ?)", (timeline_id,))
                db.execute(f"PRAGMA application_id = {_APP_ID}")
                db.execute(f"PRAGMA user_version = {_VERSION}")
            elif app_id != _APP_ID or version != _VERSION:
                raise StorageError("Not a supported RTNQ database (format version 1 required)")
            row = db.execute("SELECT timeline_id FROM metadata WHERE id=1").fetchone()
            if not row or not isinstance(row[0], str) or not row[0]:
                raise StorageError("Missing timeline identity")
            self.timeline_id = row[0]

    @contextmanager
    def _connection(self, *, write=False, initialize=False, create=False):
        db = None
        try:
            # Do not silently create a replacement file after initialization.
            db = sqlite3.connect(
                self.path.as_uri() + ("?mode=rwc" if create else "?mode=rw"),
                uri=True, timeout=5, isolation_level=None,
            )
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not initialize:
                self._verify_identity(db)
            yield db
            db.commit()
        except sqlite3.Error as exc:
            if db is not None and db.in_transaction:
                db.rollback()
            raise StorageError(f"SQLite operation failed: {exc}") from exc
        except BaseException:
            if db is not None and db.in_transaction:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()

    def _verify_identity(self, db):
        app = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if app != _APP_ID or version != _VERSION:
            raise StorageError("Database format changed")
        row = db.execute("SELECT timeline_id FROM metadata WHERE id=1").fetchone()
        if row != (self.timeline_id,):
            raise StorageError("Database timeline identity changed")

    @staticmethod
    def _check_head(db, expected):
        actual = db.execute("SELECT COALESCE(MAX(revision),0) FROM commits").fetchone()[0]
        if actual != expected:
            raise StorageConflict(f"Database revision is {actual}; local revision is {expected}. Reopen Timeline.")

    def check_head(self, expected):
        with self._connection() as db:
            self._check_head(db, expected)

    @staticmethod
    def _encode(commit):
        data = asdict(commit)
        data["recorded_at"] = commit.recorded_at.isoformat()
        data["effective_at"] = commit.effective_at.isoformat()
        try:
            return json.dumps(data, allow_nan=False, ensure_ascii=True, separators=(",", ":"))
        except (ValueError, TypeError, OverflowError) as exc:
            raise StorageError("Commit cannot be encoded as JSON") from exc

    @staticmethod
    def _decode(body, *, share=None):
        # Import here to avoid a module cycle; do not deserialize executable objects.
        from .timeline import Change, Commit, Record, _clone, _name, _utc
        from .effects import EffectIntent

        def reject_constant(value):
            raise ValueError(f"Invalid JSON constant {value}")

        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON key in commit")
                if share is not None:
                    key = share(key)
                    # Unique commit IDs and timestamps would fill the bounded
                    # pool without improving repeated structural strings.
                    if type(value) is str and key not in ("commit_id", "recorded_at", "effective_at"):
                        value = share(value)
                result[key] = value
            return result

        def object_shape(value, keys, label):
            if type(value) is not dict or value.keys() != keys:
                raise ValueError(f"Invalid {label} object")

        data = json.loads(body, parse_constant=reject_constant,
                          object_pairs_hook=unique_object)
        object_shape(data, {
            "commit_id", "timeline_id", "revision", "parent_revision",
            "recorded_at", "effective_at", "action_id", "action_version",
            "schema_version", "inputs", "changes", "effect_intents",
        }, "commit")
        for key in ("revision", "parent_revision", "schema_version"):
            if type(data[key]) is not int:
                raise ValueError(f"Invalid integer metadata: {key}")
        if (data["revision"] < 1 or data["parent_revision"] < 0 or
                data["schema_version"] != 1):
            raise ValueError("Invalid commit revision or schema version")
        for key in ("recorded_at", "effective_at"):
            if type(data[key]) is not str:
                raise ValueError("Invalid commit timestamp")
            data[key] = _utc(datetime.fromisoformat(data[key]))
        if data["effective_at"] == data["recorded_at"]:
            data["effective_at"] = data["recorded_at"]
        for key in ("commit_id", "timeline_id", "action_id", "action_version"):
            _name(data[key], key)
        if type(data["inputs"]) is not dict:
            raise ValueError("Invalid inputs")
        data["inputs"] = _clone(data["inputs"])
        if type(data["changes"]) is not list:
            raise ValueError("Invalid changes array")
        changes = []
        for raw in data["changes"]:
            object_shape(raw, {"kind", "record_id", "record"}, "change")
            kind = raw["kind"]
            if type(kind) is not str or kind not in ("create", "update", "delete"):
                raise ValueError("Invalid change kind")
            record = raw["record"]
            if (kind == "delete") != (record is None):
                raise ValueError("Invalid change record")
            if record is not None:
                object_shape(record, {"id", "model", "fields"}, "record")
                if type(record["fields"]) is not dict:
                    raise ValueError("Invalid record fields")
                record = Record(_name(record["id"], "record id"),
                                _name(record["model"], "model"), _clone(record["fields"]))
            changes.append(Change(kind, _name(raw["record_id"], "record id"), record))
        data["changes"] = tuple(changes)
        if type(data["effect_intents"]) is not list:
            raise ValueError("Invalid effect intents array")
        intents = []
        for raw in data["effect_intents"]:
            object_shape(raw, {"id", "name", "payload"}, "effect intent")
            if type(raw["payload"]) is not dict:
                raise ValueError("Invalid effect payload")
            intents.append(EffectIntent(_name(raw["id"], "effect id"),
                                        _name(raw["name"], "effect name"), _clone(raw["payload"])))
        data["effect_intents"] = tuple(intents)
        return Commit(**data)

    def load(self):
        """Stream and validate a consistent log; retain decoded commits only."""
        commits, records, intent_revisions = [], {}, {}
        # Local, bounded deduplication of exact immutable strings. Never use
        # global interning for arbitrary persisted/user data. Mutable containers
        # remain independent; the pool is discarded when loading finishes.
        strings = {}

        def share(value):
            if len(value) > 128:
                return value
            if value in strings:
                return strings[value]
            if len(strings) < 4096:
                strings[value] = value
            return value

        try:
            # Keep both reads in the same SQLite snapshot. Do not materialize
            # all encoded JSON bodies before building the in-memory journal.
            with self._connection() as db:
                rows = db.execute("SELECT revision, commit_id, body FROM commits ORDER BY revision")
                for expected, (revision, commit_id, body) in enumerate(rows, 1):
                    commit = self._decode(body, share=share)
                    if (revision != expected or commit.revision != expected or
                        commit.parent_revision != expected - 1 or commit.commit_id != commit_id or
                        commit.timeline_id != self.timeline_id or commit.schema_version != 1 or
                        commit.effective_at != commit.recorded_at or
                        (commits and commit.recorded_at < commits[-1].recorded_at)):
                        raise ValueError("Invalid commit sequence or metadata")
                    for change in commit.changes:
                        key, record = change.record_id, change.record
                        if change.kind == "delete" and record is None and key in records:
                            del records[key]
                        elif (change.kind == "create" and key not in records and
                              record is not None and record.id == key):
                            records[key] = record
                        elif (change.kind == "update" and key in records and
                              record is not None and record.id == key and
                              record.model == records[key].model):
                            records[key] = record
                        else:
                            raise ValueError("Invalid change in commit")
                    for intent in commit.effect_intents:
                        if intent.id in intent_revisions:
                            raise ValueError("Duplicate effect identity")
                        intent_revisions[intent.id] = revision
                    commits.append(commit)
                for effect_id, revision, status in db.execute("SELECT id, revision, status FROM effects"):
                    if (effect_id not in intent_revisions or intent_revisions.pop(effect_id) != revision
                            or status not in ("pending", "running", "succeeded", "uncertain")):
                        raise ValueError("Effect index does not match committed intents")
                if intent_revisions:
                    raise ValueError("Effect index does not match committed intents")
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
            raise StorageError("Invalid RTNQ commit log") from exc
        return commits, records

    def append(self, commit):
        body = self._encode(commit)
        with self._connection(write=True) as db:
            self._check_head(db, commit.parent_revision)
            db.execute("INSERT INTO commits VALUES (?, ?, ?)", (commit.revision, commit.commit_id, body))
            db.executemany("INSERT INTO effects VALUES (?, ?, 'pending')",
                           [(intent.id, commit.revision) for intent in commit.effect_intents])

    def statuses(self):
        with self._connection() as db:
            return dict(db.execute("SELECT id, status FROM effects"))

    def transition(self, effect_id, previous, target, *, expected_revision=None):
        with self._connection(write=True) as db:
            if expected_revision is not None:
                self._check_head(db, expected_revision)
            result = db.execute(
                "UPDATE effects SET status=? WHERE id=? AND status=?",
                (target, effect_id, previous),
            )
            return result.rowcount == 1
