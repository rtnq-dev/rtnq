"""Composable, eager queries over detached model state."""

from dataclasses import dataclass
from inspect import isawaitable, iscoroutine, iscoroutinefunction

from .derived import _Evaluation
from .scenario import _same_value
from .timeline import ValidationError, _clone


class QueryError(ValidationError):
    """Invalid query operation or incompatible values."""


class QueryRow:
    """Read-only detached record with the registered model's derived fields."""

    __slots__ = ("_definition", "_id", "_data")

    def __init__(self, definition, record):
        definition._check_record(record)
        object.__setattr__(self, "_definition", definition)
        object.__setattr__(self, "_id", record.id)
        object.__setattr__(self, "_data", _clone(record.fields))

    @property
    def id(self):
        return self._id

    def __getattr__(self, name):
        if name in self._data:
            return _clone(self._data[name])
        if name in self._definition._derived:
            return _Evaluation(self._definition, self._data, self.id).get(name)
        raise AttributeError(name)

    def to_dict(self, *, include_derived=False):
        data = _clone(self._data)
        if include_derived:
            evaluation = _Evaluation(self._definition, data, self.id)
            data.update({key: evaluation.get(key) for key in self._definition._derived})
        return data

    def __setattr__(self, name, value):
        raise AttributeError("Query rows are read-only; get a bound model by ID to write")

    def __delattr__(self, name):
        raise AttributeError("Query rows are read-only")


def _callback(fn):
    if not callable(fn) or iscoroutinefunction(fn):
        raise QueryError("Query callbacks must be synchronous callables")
    return fn


def _call(fn, row):
    value = fn(row)
    if isawaitable(value):
        if iscoroutine(value):
            value.close()
        raise QueryError("Asynchronous query results are unsupported")
    return value


def _nonnegative(value):
    if type(value) is not int or value < 0:
        raise QueryError("Limit and offset must be nonnegative integers")
    return value


@dataclass(frozen=True)
class QueryGroup:
    key: object
    rows: "Query"


class Query:
    """An eager immutable-by-public-API collection of snapshot rows."""

    __slots__ = ("_definition", "_rows")

    def __init__(self, definition, records):
        self._definition = definition
        # Stable initial order, independent of backend insertion order.
        self._rows = tuple(QueryRow(definition, record)
                           for record in sorted(records, key=lambda r: r.id))

    def _with(self, rows):
        result = object.__new__(Query)
        result._definition = self._definition
        result._rows = tuple(rows)
        return result

    def _selector(self, selector):
        if type(selector) is str:
            if selector != "id" and selector not in self._definition.field_types:
                raise QueryError(f"Unknown query field: {selector}")
            return lambda row: getattr(row, selector)
        return _callback(selector)

    def where(self, predicate):
        predicate = _callback(predicate)
        selected = []
        for row in self._rows:
            value = _call(predicate, row)
            if type(value) is not bool:
                raise QueryError("Query predicate must return bool")
            if value:
                selected.append(row)
        return self._with(selected)

    def match(self, /, **fields):
        """Filter by exact managed equality on stored fields or record ID."""
        if not fields:
            raise QueryError("match requires at least one field")
        for name in fields:
            if name != "id" and name not in self._definition._defaults:
                raise QueryError(f"Unknown stored query field: {name}")
        expected = _clone(fields)
        # QueryRow owns detached managed data; no derived callbacks or
        # overloaded Python equality are needed for these exact filters.
        return self._with(row for row in self._rows if all(
            _same_value(row.id if name == "id" else row._data[name], value)
            for name, value in expected.items()))

    def order_by(self, selector, *, descending=False):
        if type(descending) is not bool:
            raise QueryError("descending must be bool")
        fn = self._selector(selector)
        pairs = []
        category = None
        for row in self._rows:
            key = _clone(_call(fn, row))
            kind = "number" if type(key) in (int, float) else type(key)
            if kind not in ("number", str, bool) or (category is not None and category != kind):
                raise QueryError("Sort keys must be compatible numbers, strings or booleans")
            category = kind
            pairs.append((key, row))
        pairs.sort(key=lambda pair: pair[0], reverse=descending)
        return self._with(row for _, row in pairs)

    def limit(self, count):
        return self._with(self._rows[:_nonnegative(count)])

    def offset(self, count):
        return self._with(self._rows[_nonnegative(count):])

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def one(self):
        """Return exactly one detached row, or raise QueryError."""
        count = len(self._rows)
        if count != 1:
            raise QueryError(f"Expected exactly one {self._definition.name} record; found {count}")
        return self._rows[0]

    def count(self):
        return len(self._rows)

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)

    def values(self, selector):
        fn = self._selector(selector)
        return tuple(_clone(_call(fn, row)) for row in self._rows)

    def group_by(self, selector):
        fn = self._selector(selector)
        groups = {}
        for row in self._rows:
            key = _clone(_call(fn, row))
            if type(key) not in (type(None), bool, int, float, str):
                raise QueryError("Group keys must be scalar managed values")
            # Python equality merges True, 1 and 1.0; RTNQ does not.
            groups.setdefault((type(key), key), []).append(row)
        return tuple(QueryGroup(key, self._with(rows))
                     for (_, key), rows in groups.items())

    def _numbers(self, selector):
        values = self.values(selector)
        if any(type(value) not in (int, float) for value in values):
            raise QueryError("Numeric aggregates require int or float values, excluding bool")
        return values

    def sum(self, selector):
        try:
            return _clone(sum(self._numbers(selector)))
        except OverflowError as exc:
            raise QueryError("Numeric aggregate overflow") from exc

    def avg(self, selector):
        values = self._numbers(selector)
        if not values:
            return None
        try:
            return _clone(sum(values) / len(values))
        except OverflowError as exc:
            raise QueryError("Numeric aggregate overflow") from exc

    def min(self, selector):
        return min(self._numbers(selector), default=None)

    def max(self, selector):
        return max(self._numbers(selector), default=None)
