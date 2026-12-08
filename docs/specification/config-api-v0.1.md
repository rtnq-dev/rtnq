# Configuration API

Status: experimental implementation, standard library only.

```toml
[settings]
database = "store.sqlite3"
debug = true
port = 8000

[profiles.production]
debug = false

[env]
port = "STORE_PORT"

[secrets]
api_token = "STORE_TOKEN"
```

```python
from rtnq import App, Config

config = Config().load("rtnq.toml", profile="production")
app = App("Store", database=config.database)
app.config.load("rtnq.toml", profile="production")
print(app.config.debug)
```

- Explicit load precedence is supplied defaults, settings table, selected
  profile, declared environment overrides. Merge is top-level replacement,
  not recursive. No automatic profile or dotenv discovery. File settings can
  replace default types; profiles must preserve the resulting exact type.
  Supported values are managed scalar/list/map types. TOML dates and nonfinite
  floats are rejected. Setting and secret names must be public nonreserved
  Python identifiers.
- Environment bindings reference existing scalar settings. Strings are raw,
  booleans are case-insensitive true/false, and numbers must parse as the exact
  TOML numeric type. Absent overrides retain the prior layer. Only explicitly
  declared environment variables are read. An injected environ map is supported.
- Secrets are required nonempty environment strings under a separate secrets
  table of variable names, not literal secret values. Access with secret(name).
  They are not included in to_dict(), normal attribute access or repr().
  An environment variable declared as a secret source cannot also supply an
  ordinary setting, even under another name. This structural check applies to
  validate and load before environment values are read. Multiple secret aliases
  are allowed; different environment variable names can still contain the same
  value, and trusted code must avoid copying secrets into settings.
  Errors do not include environment values. This is not encrypted memory or
  a vault. Do not put secrets in ordinary settings, action inputs, model fields,
  effect payloads, logs, or source code. Trusted callers can explicitly reveal
  secret strings and must protect them.
- load replaces the entire snapshot only after successful validation, with
  defensive copies. Read using attributes, get(key[, default]) or to_dict().
  Config.validate(path) checks file structure without resolving environment
  values. The CLI check uses file-only validation, so CLI manifests must
  declare their settings in the file, not only Python defaults.
- App.config is a separate configuration object. Load outside active sessions
  and transactions; it is not recorded in Timeline, included in scenarios,
  or automatically applied to the database or any other runtime options.
  Construct App with the desired database explicitly. Config-dependent
  business decisions must be captured as appropriate nonsecret action inputs
  for reproducible replay; arbitrary Python closures can bypass the contract.
- No remote secret manager, hot reload, encrypted storage, automatic schema
  migration or process environment mutation. Unrelated TOML sections (including
  project manifest) are ignored by Config; CLI separately checks its manifest.

See [example](../../examples/config_basics.py),
[tests](../../tests/test_config.py) and [getting started](../guides/getting-started.md).
