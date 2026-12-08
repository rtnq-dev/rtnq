"""CLI integration tests against the source package."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from rtnq import __version__
from rtnq.cli import ProjectError, new_project


SRC = Path(__file__).resolve().parents[1] / "src"


class CLITests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}

    def cli(self, *args, cwd=None):
        # These are correctness checks, not a startup latency benchmark.
        # Windows service runners may take longer to launch nested interpreters.
        timeout = 60 if os.name == "nt" else 20
        started = monotonic()
        try:
            return subprocess.run([sys.executable, "-m", "rtnq", *args],
                                  cwd=cwd or self.root, env=self.env,
                                  capture_output=True, text=True, encoding="utf-8",
                                  timeout=timeout)
        finally:
            elapsed = monotonic() - started
            if elapsed >= 10:
                # Report only the command name, not paths or argument values.
                print(f"CLI timing: {args[0]} took {elapsed:.2f}s (limit {timeout}s)",
                      file=sys.stderr, flush=True)

    def make(self):
        return new_project("my_app", parent=self.root)

    def test_version(self):
        result = self.cli("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"RTNQ {__version__}")

    def test_help(self):
        result = self.cli("--help")
        self.assertEqual(result.returncode, 0)
        for command in ("new", "check", "run", "studio"):
            self.assertIn(command, result.stdout)

    def test_generate_check_and_run(self):
        result = self.cli("new", "my_app")
        self.assertEqual(result.returncode, 0, result.stderr)
        project = self.root / "my_app"
        self.assertEqual({p.name for p in project.iterdir()},
                         {"app.py", "README.md", "rtnq.toml", ".gitignore"})
        result = self.cli("check", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("run", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("PAST TOTAL: 5000", "LIVE TOTAL: 6000",
                     "SIMULATED TOTAL: 7500", "REPLAY VERIFIED: 6000"):
            self.assertIn(line, result.stdout)
        self.assertEqual(self.cli("run", cwd=project).stdout, result.stdout)

    def test_studio_generated_project(self):
        import json
        project = self.make()
        result = self.cli("studio", "--project", str(project), "--inspect")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("STUDIO INSPECT: "))
        data = json.loads(result.stdout.split("STUDIO INSPECT: ", 1)[1])
        self.assertEqual((data["revision"], data["models"], data["actions"]), (2, 1, 1))
        self.assertFalse(data["replay_enabled"])
        enabled = self.cli("studio", "--project", str(project), "--inspect", "--enable-replay")
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        self.assertTrue(json.loads(enabled.stdout.split("STUDIO INSPECT: ", 1)[1])["replay_enabled"])

    def test_studio_scenario_permissions(self):
        import json
        project = self.make()
        result = self.cli("studio", "--project", str(project), "--inspect", "--enable-scenarios", "--allow-apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        d = json.loads(result.stdout.split("STUDIO INSPECT: ", 1)[1])
        self.assertTrue(d["scenarios_enabled"])
        self.assertTrue(d["allow_apply"])
        self.assertFalse(d["read_only"])
        self.assertNotEqual(self.cli("studio", "--inspect", "--allow-apply", cwd=project).returncode, 0)

    def test_studio_correction_permissions(self):
        import json
        project = self.make()
        result = self.cli("studio", "--project", str(project), "--inspect",
                          "--enable-corrections", "--allow-apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        d = json.loads(result.stdout.split("STUDIO INSPECT: ", 1)[1])
        self.assertTrue(d["corrections_enabled"])
        self.assertFalse(d["scenarios_enabled"])
        self.assertTrue(d["allow_apply"])

    def test_studio_scheduler_permissions(self):
        import json
        project = self.make()
        result = self.cli("studio", "--project", str(project), "--inspect",
                          "--enable-scheduler", "--allow-apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        d = json.loads(result.stdout.split("STUDIO INSPECT: ", 1)[1])
        self.assertTrue(d["scheduler_enabled"])
        self.assertTrue(d["allow_apply"])

    def test_studio_exported_app_without_main(self):
        project = self.make()
        (project / "app.py").write_text(
            "from rtnq import App\napp = App('Existing')\n"
            "if __name__ == '__main__': raise RuntimeError('main ran')\n",
            encoding="utf-8")
        result = self.cli("studio", "--project", str(project), "--inspect")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"application": "Existing"', result.stdout)

    def test_studio_invalid_factory(self):
        project = self.make()
        (project / "app.py").write_text("def studio_app(): return 12\n", encoding="utf-8")
        self.assertNotEqual(self.cli("studio", "--inspect", cwd=project).returncode, 0)

    def test_existing_directory_not_overwritten(self):
        project = self.make()
        marker = project / "app.py"
        marker.write_text("# user code\n", encoding="utf-8")
        result = self.cli("new", "my_app")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "# user code\n")

    def test_existing_file_not_overwritten(self):
        marker = self.root / "my_app"
        marker.write_text("keep", encoding="utf-8")
        self.assertNotEqual(self.cli("new", "my_app").returncode, 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_invalid_names(self):
        for name in ("", "../escape", "a/b", "a\\b", "9bad", "MyApp", "a b",
                     "con", "nul", "com1", "a" * 65, "č"):
            with self.subTest(name=name), self.assertRaises(ProjectError):
                new_project(name, parent=self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_check_does_not_execute_project(self):
        project = self.make()
        (project / "app.py").write_text("raise RuntimeError('not executed')\n", encoding="utf-8")
        self.assertEqual(self.cli("check", cwd=project).returncode, 0)
        self.assertNotEqual(self.cli("run", cwd=project).returncode, 0)

    def test_invalid_manifest(self):
        project = self.make()
        for value in ("[project", '[project]\nname="my_app"\nformat=2\n',
                      '[project]\nname="my_app"\nformat=true\n',
                      '[project]\nname="../escape"\nformat=1\n'):
            (project / "rtnq.toml").write_text(value, encoding="utf-8")
            result = self.cli("check", cwd=project)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("rtnq:", result.stderr)

    def test_missing_and_invalid_entry(self):
        project = self.make()
        (project / "app.py").unlink()
        self.assertNotEqual(self.cli("run", cwd=project).returncode, 0)
        (project / "app.py").write_text("def broken(\n", encoding="utf-8")
        self.assertNotEqual(self.cli("check", cwd=project).returncode, 0)

    def test_run_external_path_with_spaces_and_exit_status(self):
        folder = self.root / "folder with spaces"
        folder.mkdir()
        project = new_project("demo", parent=folder)
        (project / "app.py").write_text(
            "from pathlib import Path\nimport sys\n"
            "assert Path('rtnq.toml').is_file()\nsys.exit(7)\n", encoding="utf-8")
        result = self.cli("run", "--project", str(project))
        self.assertEqual(result.returncode, 7, result.stderr)

    def test_modular_template_run_studio_and_generated_tests(self):
        import json
        result = self.cli("new", "modular_app", "--template", "modular")
        self.assertEqual(result.returncode, 0, result.stderr)
        project = self.root / "modular_app"
        self.assertTrue((project / "application" / "models.py").is_file())
        self.assertEqual(self.cli("check", cwd=project).returncode, 0)
        result = self.cli("run", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("PAST TOTAL: 5000", "LIVE TOTAL: 6000",
                     "SIMULATED TOTAL: 7500", "REPLAY VERIFIED: 6000"):
            self.assertIn(line, result.stdout)
        result = self.cli("studio", "--inspect", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        overview = json.loads(result.stdout.split("STUDIO INSPECT: ", 1)[1])
        self.assertEqual((overview["revision"], overview["models"], overview["actions"]), (2, 1, 2))
        test = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                              cwd=project, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(test.returncode, 0, test.stderr)

    def test_modular_check_compiles_nested_code_without_execution(self):
        project = new_project("modular", parent=self.root, template="modular")
        extra = project / "application" / "extra.py"
        extra.write_text("raise RuntimeError('not executed')\n", encoding="utf-8")
        self.assertEqual(self.cli("check", cwd=project).returncode, 0)
        extra.write_text("def broken(\n", encoding="utf-8")
        self.assertNotEqual(self.cli("check", cwd=project).returncode, 0)

    def test_modular_missing_required_file(self):
        project = new_project("modular", parent=self.root, template="modular")
        (project / "application" / "models.py").unlink()
        self.assertNotEqual(self.cli("check", cwd=project).returncode, 0)

    def test_invalid_template_and_layout(self):
        with self.assertRaises(ProjectError):
            new_project("invalid", parent=self.root, template="unknown")
        self.assertFalse((self.root / "invalid").exists())
        project = self.make()
        manifest = project / "rtnq.toml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace("format = 1", 'format = 1\nlayout = "unknown"'), encoding="utf-8")
        self.assertNotEqual(self.cli("check", cwd=project).returncode, 0)

    def test_doctor_absent_project(self):
        import json
        result = self.cli("doctor", "--json")
        data = json.loads(result.stdout)
        self.assertEqual(data["rtnq_version"], __version__)
        self.assertEqual(data["project"]["status"], "absent")
        self.assertTrue(Path(data["runtime_file"]).is_file())
        self.assertTrue(Path(data["python_executable"]).is_file())
        self.assertIn("distribution_version", data)

    def test_doctor_static_check_and_no_source_leak(self):
        import json
        project = self.make()
        entry = project / "app.py"
        entry.write_text("raise RuntimeError('private value')\n", encoding="utf-8")
        result = self.cli("doctor", "--json", "--project", str(project))
        self.assertEqual(json.loads(result.stdout)["project"]["status"], "valid")
        entry.write_text("private_secret = (\n", encoding="utf-8")
        result = self.cli("doctor", "--json", "--project", str(project))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["project"]["status"], "invalid")
        self.assertNotIn("private_secret", result.stdout + result.stderr)

    def test_no_project(self):
        self.assertNotEqual(self.cli("run").returncode, 0)

    def test_symlink_entry_rejected(self):
        project = self.make()
        entry = project / "app.py"
        entry.unlink()
        other = self.root / "other.py"
        other.write_text("print('outside')\n", encoding="utf-8")
        try:
            entry.symlink_to(other)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks unavailable on this machine")
        self.assertNotEqual(self.cli("run", cwd=project).returncode, 0)


if __name__ == "__main__":
    unittest.main()
