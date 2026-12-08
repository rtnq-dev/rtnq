"""Explicit, non-temporal configuration with environment-only secret bindings."""

from contextlib import nullcontext
from keyword import iskeyword
from math import isfinite
import os
from pathlib import Path
import re
from threading import RLock
import tomllib

from .timeline import _clone, UnsupportedValue


class ConfigError(ValueError):
    """Invalid configuration; environment values are not included in diagnostics."""


_ENV = re.compile(r"[A-Z_][A-Z0-9_]*\Z", re.ASCII)
_MISSING = object()


def _key(key):
    if (type(key) is not str or not key.isidentifier() or iskeyword(key)
            or key.startswith("_") or key in dir(Config)):
        raise ConfigError("Invalid or reserved configuration key")
    return key


def _mapping(value):
    if type(value) is not dict:
        raise ConfigError("Configuration section must be a table")
    for key in value:
        _key(key)
    try:
        return _clone(value)
    except UnsupportedValue:
        raise ConfigError("Unsupported configuration value") from None


def _read(path):
    try:
        with Path(path).open("rb") as source:
            return tomllib.load(source)
    except (OSError, ValueError):
        raise ConfigError("Cannot read configuration TOML") from None


def _sections(path, defaults):
    raw = _read(path)
    values = _mapping(defaults)
    values.update(_mapping(raw.get("settings", {})))
    profiles = raw.get("profiles", {})
    if type(profiles) is not dict:
        raise ConfigError("Profiles must be a table")
    for name, profile in profiles.items():
        if not name or type(profile) is not dict:
            raise ConfigError("Invalid profile")
        profile = _mapping(profile)
        if profile.keys() - values.keys():
            raise ConfigError("Profile overrides must name existing settings")
        for key, value in profile.items():
            if type(value) is not type(values[key]):
                raise ConfigError(f"Profile type mismatch for setting {key}")
    env = _mapping(raw.get("env", {}))
    secrets = _mapping(raw.get("secrets", {}))
    if env.keys() - values.keys():
        raise ConfigError("Environment bindings must name existing settings")
    if secrets.keys() & values.keys():
        raise ConfigError("Secret names must not also be settings")
    for bindings in (env, secrets):
        for key, name in bindings.items():
            if type(name) is not str or not _ENV.fullmatch(name):
                raise ConfigError(f"Invalid environment variable binding for {key}")
    # A secret environment source must not also flow into ordinary exports.
    if set(env.values()) & set(secrets.values()):
        raise ConfigError("Secret environment bindings must not also supply settings")
    if any(type(values[key]) not in (str, bool, int, float) for key in env):
        raise ConfigError("Environment overrides support scalar settings only")
    return values, profiles, env, secrets


def _parse(raw, default, key):
    if type(raw) is not str:
        raise ConfigError(f"Invalid environment value for setting {key}")
    if type(default) is str:
        return raw
    if type(default) is bool:
        if raw.lower() in ("true", "false"):
            return raw.lower() == "true"
        raise ConfigError(f"Invalid environment boolean for setting {key}")
    try:
        result = tomllib.loads("value = " + raw)
        value = result["value"]
        if result.keys() != {"value"} or type(value) is not type(default):
            raise ValueError
        if type(value) is float and not isfinite(value):
            raise ValueError
        return value
    except (ValueError, KeyError):
        raise ConfigError(f"Invalid environment number for setting {key}") from None


class Config:
    """Atomically replace a detached configuration snapshot on explicit load."""

    def __init__(self, *, guard=None):
        self._lock = RLock()
        self._guard = guard or nullcontext
        self._values = {}
        self._secrets = {}
        self._profile = None

    def __repr__(self):
        return "Config(<values omitted>)"

    @staticmethod
    def validate(path, *, defaults=None):
        """Validate file structure without reading environment variables."""
        _sections(path, {} if defaults is None else defaults)

    def load(self, path, *, defaults=None, profile=None, environ=None):
        """Defaults < settings < selected profile < declared environment overrides."""
        with self._guard(), self._lock:
            values, profiles, bindings, secret_bindings = _sections(
                path, {} if defaults is None else defaults
            )
            if profile is not None:
                if type(profile) is not str or profile not in profiles:
                    raise ConfigError("Unknown configuration profile")
                values.update(profiles[profile])
            source = os.environ if environ is None else environ
            for key, name in bindings.items():
                if name in source:
                    values[key] = _parse(source[name], values[key], key)
            secrets = {}
            for key, name in secret_bindings.items():
                value = source.get(name)
                if type(value) is not str or not value:
                    raise ConfigError(f"Missing required secret: {key}")
                secrets[key] = value
            self._values = _clone(values)
            self._secrets = secrets
            self._profile = profile
        return self

    @property
    def profile(self):
        with self._lock:
            return self._profile

    def get(self, key, default=_MISSING):
        with self._lock:
            if key in self._values:
                return _clone(self._values[key])
            if default is _MISSING:
                raise ConfigError("Configuration setting not found")
            return _clone(default)

    def secret(self, key):
        """Explicitly reveal an environment-only secret to trusted application code."""
        with self._lock:
            if key not in self._secrets:
                raise ConfigError("Configuration secret not found")
            return self._secrets[key]

    def to_dict(self):
        with self._lock:
            return _clone(self._values)

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        with self._lock:
            if key not in self._values:
                raise AttributeError(key)
            return _clone(self._values[key])

    def __setattr__(self, key, value):
        if not key.startswith("_"):
            raise AttributeError("Configuration settings are read-only; load a snapshot")
        object.__setattr__(self, key, value)
