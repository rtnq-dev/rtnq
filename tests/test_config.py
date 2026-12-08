"""Configuration acceptance tests."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rtnq import App, Config, ConfigError, TransactionError
from rtnq.cli import check_project, new_project


BASE = """
[settings]
database = "store.sqlite3"
debug = true
port = 8000
rate = 1.5
tags = ["a"]
[profiles.production]
debug = false
port = 9000
[env]
port = "STORE_PORT"
debug = "STORE_DEBUG"
rate = "STORE_RATE"
database = "STORE_DATABASE"
[secrets]
api_token = "STORE_TOKEN"
"""


class ConfigTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "rtnq.toml"
        self.path.write_text(BASE, encoding="utf-8")
        self.config = Config()

    def load(self, **kwargs):
        return self.config.load(self.path, **{
            "environ": {"STORE_TOKEN": "test-secret"}, **kwargs,
        })

    def test_defaults_file_profile_environment_precedence(self):
        c = self.load(defaults={"port": 7000, "region": "EU"},
                      profile="production", environ={
                          "STORE_TOKEN": "test-secret", "STORE_PORT": "9100",
                          "STORE_DEBUG": "TRUE", "STORE_RATE": "2.5",
                          "STORE_DATABASE": "other.sqlite3", "UNRELATED": "ignored",
                      })
        self.assertEqual((c.port, c.debug, c.rate, c.database, c.region),
                         (9100, True, 2.5, "other.sqlite3", "EU"))
        self.assertEqual(c.profile, "production")
        self.assertNotIn("UNRELATED", c.to_dict())
        self.assertIs(type(c.port), int)

    def test_missing_optional_environment_retains_profile(self):
        c = self.load(profile="production")
        self.assertEqual((c.port, c.debug), (9000, False))
        self.load()
        self.assertEqual((c.port, c.debug, c.profile), (8000, True, None))

    def test_real_environment_is_read_explicitly(self):
        with patch.dict(os.environ, {"STORE_TOKEN": "abc", "STORE_PORT": "1234"}, clear=True):
            self.config.load(self.path)
        self.assertEqual(self.config.port, 1234)
        self.assertEqual(self.config.secret("api_token"), "abc")

    def test_secrets_are_separate_and_repr_omits_values(self):
        c = self.load()
        self.assertEqual(c.secret("api_token"), "test-secret")
        self.assertNotIn("api_token", c.to_dict())
        self.assertNotIn("test-secret", repr(c))
        self.assertNotIn("store.sqlite3", repr(c))
        with self.assertRaises(AttributeError):
            _ = c.api_token
        with self.assertRaises(ConfigError):
            c.get("api_token")

    def test_secret_environment_source_cannot_supply_ordinary_setting(self):
        self.load(profile="production")
        before = self.config.to_dict()
        self.path.write_text(BASE.replace('database = "STORE_DATABASE"',
                                          'database = "STORE_TOKEN"'), encoding="utf-8")
        for environment in ({}, {"STORE_TOKEN": "synthetic-secret-value"}):
            with self.subTest(environment_present=bool(environment)):
                with self.assertRaisesRegex(ConfigError, "Secret environment bindings"):
                    Config.validate(self.path)
                with self.assertRaisesRegex(ConfigError, "Secret environment bindings") as cm:
                    self.config.load(self.path, environ=environment)
                self.assertNotIn("synthetic-secret-value", str(cm.exception))
                self.assertEqual(self.config.to_dict(), before)
                self.assertEqual(self.config.profile, "production")
                self.assertEqual(self.config.secret("api_token"), "test-secret")
        # Multiple secret aliases are still permitted if not exposed as settings.
        self.path.write_text(BASE + 'second_token = "STORE_TOKEN"\n', encoding="utf-8")
        self.load()
        self.assertEqual(self.config.secret("second_token"), "test-secret")
        self.assertNotIn("second_token", self.config.to_dict())

    def test_missing_secret_and_atomic_reload(self):
        self.load(profile="production")
        before = self.config.to_dict()
        with self.assertRaisesRegex(ConfigError, "Missing required secret"):
            self.load(environ={"STORE_PORT": "9001"})
        self.assertEqual(self.config.to_dict(), before)
        self.assertEqual(self.config.profile, "production")
        self.assertEqual(self.config.secret("api_token"), "test-secret")

    def test_bad_environment_diagnostics_do_not_leak_values(self):
        self.load()
        for key, value in (("STORE_PORT", "secret-invalid"),
                           ("STORE_PORT", "1.5"), ("STORE_DEBUG", "yes"),
                           ("STORE_RATE", "inf"), ("STORE_RATE", "1.0\nother = 2")):
            with self.subTest(key=key, value=value):
                with self.assertRaises(ConfigError) as cm:
                    self.load(environ={"STORE_TOKEN": "test-secret", key: value})
                self.assertNotIn(value, str(cm.exception))
        self.assertEqual(self.config.port, 8000)

    def test_readonly_and_detached(self):
        c = self.load(defaults={"nested": {"items": [1]}})
        c.tags.append("b")
        c.to_dict()["nested"]["items"].append(2)
        self.assertEqual(c.tags, ["a"])
        self.assertEqual(c.nested, {"items": [1]})
        with self.assertRaises(AttributeError):
            c.port = 10
        self.assertEqual(c.get("missing", 3), 3)
        with self.assertRaises(ConfigError):
            c.get("missing")

    def test_unknown_profile_is_rejected(self):
        with self.assertRaises(ConfigError):
            self.load(profile="missing")

    def test_invalid_toml_and_reserved_keys(self):
        for content in ('[settings', '[settings]\nload=1',
                        '[settings]\nx=1979-05-27',
                        '[settings]\nx=nan',
                        '[settings]\nx=1\n[profiles.prod]\nx=true',
                        '[settings]\nx=1\n[profiles.prod]\ny=2',
                        '[env]\nx="X"',
                        '[settings]\nx=[]\n[env]\nx="X"',
                        '[settings]\nx=1\n[secrets]\nx="X"',
                        '[secrets]\nx="not-an-env-name"'):
            self.path.write_text(content, encoding="utf-8")
            with self.subTest(content=content), self.assertRaises(ConfigError):
                self.load()

    def test_structural_validation_does_not_require_secrets(self):
        with patch.dict(os.environ, {}, clear=True):
            Config.validate(self.path)
            with self.assertRaises(ConfigError):
                self.config.load(self.path)

    def test_application_configuration_not_temporal(self):
        app = App("Store")
        app.config.load(self.path, environ={"STORE_TOKEN": "test-secret"})
        self.assertEqual(app.timeline.history(), ())
        self.assertEqual(app.timeline.effects(), ())
        branch = app.fork()
        self.assertFalse(hasattr(branch, "config"))
        self.assertFalse(hasattr(app.at(), "config"))
        branch.discard()
        self.assertEqual(app.config.database, "store.sqlite3")
        self.assertIsNone(app.timeline._storage)

    def test_configuration_reload_guards(self):
        app = App("Store")
        def load():
            app.config.load(self.path, environ={"STORE_TOKEN": "test-secret"})
        with app.session():
            with self.assertRaises(TransactionError):
                load()
        with app.transaction():
            with self.assertRaises(TransactionError):
                load()
        branch = app.fork()
        with branch.transaction():
            with self.assertRaises(TransactionError):
                load()
        branch.discard()
        load()
        self.assertEqual(app.config.port, 8000)

    def test_generated_project_manifest_and_legacy_manifest(self):
        project = new_project("demo", parent=self.path.parent)
        manifest = project / "rtnq.toml"
        self.assertEqual(Config().load(manifest, environ={}).start_price, 1000)
        check_project(project)
        manifest.write_text('[project]\nname="demo"\nformat=1\n', encoding="utf-8")
        check_project(project)

    def test_cli_checks_configuration_without_secret_values(self):
        project = new_project("demo", parent=self.path.parent)
        manifest = project / "rtnq.toml"
        with manifest.open("a", encoding="utf-8") as out:
            out.write('\n[secrets]\ntoken="SECRET_TOKEN"\n')
        with patch.dict(os.environ, {}, clear=True):
            check_project(project)
        with manifest.open("a", encoding="utf-8") as out:
            out.write('bad="not valid"\n')
        with self.assertRaises(ConfigError):
            check_project(project)


if __name__ == "__main__":
    unittest.main()
