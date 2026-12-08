"""Local project tooling. Run only trusted Python applications."""

import argparse
from importlib import metadata
import json
import platform
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from ._version import __version__
from .config import Config, ConfigError


class ProjectError(ValueError):
    """Invalid project name, layout or manifest."""


_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z", re.ASCII)
_RESERVED = {"con", "prn", "aux", "nul", *(
    f"{prefix}{n}" for prefix in ("com", "lpt") for n in range(10)
)}


def _project_name(name):
    if type(name) is not str or not _NAME.fullmatch(name) or name in _RESERVED:
        raise ProjectError("Use 1–64 lowercase ASCII letters, digits, underscores or hyphens; start with a letter and avoid reserved device names")
    return name


_APP = '''"""A small RTNQ demo; starts with fresh in-memory state each run."""

from rtnq import App, derived, model

Product = model("Product", name="", price=0, quantity=0,
                total=derived(lambda p: p.price * p.quantity))
app = App(__PROJECT_NAME__)
app.config.load("rtnq.toml")
app.register(Product)


@app.action("reprice", "1")
def reprice(ctx, product_id, price):
    product = ctx.get(Product, product_id)
    product.price = price
    return product.total


def seed(app):
    product = app.create(Product, name="Laptop", price=app.config.start_price, quantity=5)
    app.run("reprice", "1", product_id=product.id, price=1200)
    return product


def studio_app():
    seed(app)
    return app


def main(app):
    product = seed(app)
    past = app.at(revision=1).get(Product, product.id)
    trial = app.fork()
    trial.run("reprice", "1", product_id=product.id, price=1500)
    print("PAST TOTAL:", past.total)
    print("LIVE TOTAL:", product.total)
    print("SIMULATED TOTAL:", trial.get(Product, product.id).total)
    trial.discard()
    print("REPLAY VERIFIED:", app.replay(revision=2).result)


if __name__ == "__main__":
    app.launch(main)
'''


_MODULAR_MODELS = '''"""Application model definitions."""
from rtnq import derived, field, model

Product = model("Product", name=field("", nonempty=True),
                price=field(0, min=0), quantity=field(0, min=0),
                total=derived(lambda p: p.price * p.quantity)).strict()
'''

_MODULAR_ACTIONS = '''"""Versioned business operations."""
from .models import Product


def register_actions(app):
    @app.action("create_product", "1")
    def create_product(ctx, name, price, quantity):
        return ctx.create(Product, name=name, price=price, quantity=quantity).id

    @app.action("reprice", "1")
    def reprice(ctx, product_id, price):
        product = ctx.get(Product, product_id)
        product.price = price
        return product.total
'''

_MODULAR_APPLICATION = '''"""App factory; importing this module does not seed or open a database."""
from rtnq import App
from .actions import register_actions
from .models import Product


def build_app():
    app = App(__PROJECT_NAME__)
    app.config.load("rtnq.toml")
    app.register(Product)
    register_actions(app)
    app.web.require_projections()
    return app
'''

_MODULAR_DEMO = '''"""Explicit demo setup and temporal operations."""
from .models import Product


def seed(app):
    product_id = app.run("create_product", "1", name="Laptop",
                         price=app.config.start_price, quantity=5)
    app.run("reprice", "1", product_id=product_id, price=1200)
    return product_id


def main(app):
    product_id = seed(app)
    product = app.get(Product, product_id)
    past = app.at(revision=1).get(Product, product_id)
    trial = app.fork()
    try:
        trial.run("reprice", "1", product_id=product_id, price=1500)
        print("PAST TOTAL:", past.total)
        print("LIVE TOTAL:", product.total)
        print("SIMULATED TOTAL:", trial.get(Product, product_id).total)
    finally:
        trial.discard()
    print("REPLAY VERIFIED:", app.replay(revision=2).result)
'''

_MODULAR_ENTRY = '''"""Trusted RTNQ project entry point."""
from application.app import build_app
from application.demo import main, seed


def studio_app():
    app = build_app()
    seed(app)
    return app


if __name__ == "__main__":
    app = build_app()
    app.launch(main)
'''

_MODULAR_TEST = '''"""Run with python -m unittest discover -s tests -v."""
import unittest
from application.app import build_app
from application.demo import seed
from application.models import Product


class ApplicationTests(unittest.TestCase):
    def test_temporal_demo(self):
        app = build_app()
        product_id = seed(app)
        self.assertEqual(app.at(revision=1).get(Product, product_id).total, 5000)
        self.assertEqual(app.get(Product, product_id).total, 6000)
        self.assertEqual(app.replay(revision=2).result, 6000)
'''


def new_project(name, *, parent=None, template="simple"):
    """Create a new directory; never overwrite existing files or projects."""
    name = _project_name(name)
    if type(template) is not str or template not in ("simple", "modular"):
        raise ProjectError("Unknown project template")
    root = (Path.cwd() if parent is None else Path(parent)) / name
    # mkdir is exclusive, including for dangling symlinks.
    try:
        root.mkdir()
    except FileExistsError as exc:
        raise ProjectError(f"Destination already exists: {root}") from exc
    files = {
        "rtnq.toml": f'[project]\nname = "{name}"\nformat = 1\n\n[settings]\nstart_price = 1000\n',
        "app.py": _APP.replace("__PROJECT_NAME__", repr(name)),
        "README.md": (
            f"# {name}\n\nGenerated RTNQ demo. Run from this directory:\n\n"
            "```sh\nrtnq check\nrtnq run\nrtnq studio\n```\n\n"
            "Requires the RTNQ development package in your Python environment. "
            "This example uses memory; each run starts fresh. "
            "Only run trusted project code.\n"
        ),
        ".gitignore": "__pycache__/\n*.py[cod]\n.venv/\n.env\n*.sqlite3\n*.sqlite3-*\n",
    }
    if template == "modular":
        files["rtnq.toml"] = files["rtnq.toml"].replace("format = 1", 'format = 1\nlayout = "modular"')
        files["app.py"] = _MODULAR_ENTRY
        files["application/__init__.py"] = '"""Application package."""\n'
        files["application/models.py"] = _MODULAR_MODELS
        files["application/actions.py"] = _MODULAR_ACTIONS
        files["application/app.py"] = _MODULAR_APPLICATION.replace("__PROJECT_NAME__", repr(name))
        files["application/demo.py"] = _MODULAR_DEMO
        files["tests/test_application.py"] = _MODULAR_TEST
        files["README.md"] += (
            "\n## Structure\n\n"
            "Models, versioned actions, app factory and demo live in application/. "
            "The root app.py is the CLI/Studio entry point. The factory creates "
            "fresh memory state; importing it does not seed.\n\n"
            "Run the generated test with python -m unittest discover -s tests -v.\n"
        )
        (root / "application").mkdir()
        (root / "tests").mkdir()
    # On an I/O failure leave any partial project for inspection; never
    # recursively remove user data or overwrite files created concurrently.
    for filename, content in files.items():
        with (root / filename).open("x", encoding="utf-8", newline="\n") as out:
            out.write(content)
    return root


def check_project(directory="."):
    """Validate the versioned manifest and compile the entry script, without executing it."""
    root = Path(directory).resolve()
    manifest = root / "rtnq.toml"
    entry = root / "app.py"
    for path in (manifest, entry):
        if path.is_symlink() or not path.is_file():
            raise ProjectError(f"Expected a regular project file: {path}")
    with manifest.open("rb") as source:
        config = tomllib.load(source)
    project = config.get("project")
    if (type(project) is not dict or type(project.get("format")) is not int
            or project["format"] != 1):
        raise ProjectError("Unsupported or missing project format; expected format = 1")
    name = _project_name(project.get("name"))
    Config.validate(manifest)
    layout = project.get("layout", "simple")
    if type(layout) is not str or layout not in ("simple", "modular"):
        raise ProjectError("Unsupported project layout")
    sources = [entry]
    if layout == "modular":
        package = root / "application"
        if package.is_symlink() or not package.is_dir():
            raise ProjectError("Expected a regular application package directory")
        for filename in ("__init__.py", "app.py", "models.py", "actions.py", "demo.py"):
            path = package / filename
            if path.is_symlink() or not path.is_file():
                raise ProjectError(f"Expected a regular project file: {path}")
        # Validate the declared package, not arbitrary external dependencies.
        for path in sorted(package.rglob("*.py")):
            if path.is_symlink() or not path.is_file() or any(
                parent.is_symlink() for parent in path.parents if parent != root and parent.is_relative_to(root)
            ):
                raise ProjectError(f"Expected a regular project file: {path}")
            sources.append(path)
    # bytes preserve Python source encoding declarations.
    for path in sources:
        compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
    return root, name


def doctor(directory="."):
    """Report environment and static project status without importing app code."""
    import rtnq

    try:
        distribution = metadata.distribution("rtnq")
        installed = distribution.version
    except metadata.PackageNotFoundError:
        installed = None
    root = Path(directory).resolve()
    info = {
        "rtnq_version": __version__,
        "distribution_version": installed,
        "version_match": installed == __version__ if installed is not None else None,
        "runtime_file": str(Path(rtnq.__file__).resolve()),
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "platform": platform.system(),
        "virtual_environment": sys.prefix != sys.base_prefix,
        "project": {"path": str(root), "status": "absent", "name": None},
    }
    if (root / "rtnq.toml").exists() or (root / "rtnq.toml").is_symlink():
        try:
            _, name = check_project(root)
        except (ProjectError, ConfigError, OSError, ValueError, SyntaxError) as exc:
            # Do not print source text, configuration contents or secrets.
            info["project"].update(status="invalid", error_type=type(exc).__name__)
        else:
            info["project"].update(status="valid", name=name)
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rtnq", description="RTNQ — Code the way you think.")
    parser.add_argument("--version", action="version", version=f"RTNQ {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="Create a new demo project")
    new.add_argument("name")
    new.add_argument("--template", choices=("simple", "modular"), default="simple")
    diagnose = commands.add_parser("doctor", help="Report runtime and static project status")
    diagnose.add_argument("--project", default=".")
    diagnose.add_argument("--json", action="store_true", help="Emit machine-readable diagnostics")
    for command, help_text in (
        ("check", "Validate a project without executing it"),
        ("run", "Run a trusted local project"),
    ):
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("--project", default=".", help="Project directory (default: current directory)")
    studio = commands.add_parser("studio", help="Inspect a trusted local project")
    studio.add_argument("--project", default=".")
    studio.add_argument("--epoch-database", help="Inspect an experimental format-2 database without loading project code")
    studio.add_argument("--port", type=int, default=8765)
    studio.add_argument("--enable-replay", action="store_true", help="Allow isolated replay of trusted actions")
    studio.add_argument("--enable-scenarios", action="store_true")
    studio.add_argument("--enable-corrections", action="store_true")
    studio.add_argument("--enable-scheduler", action="store_true")
    studio.add_argument("--allow-apply", action="store_true")
    studio.add_argument("--inspect", action="store_true", help="Load project and print summary without serving")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            root = new_project(args.name, template=args.template)
            print(f"Created RTNQ project: {root.name}")
            print(f"Next: cd {root.name} && rtnq run")
            return 0
        if args.command == "doctor":
            info = doctor(args.project)
            if args.json:
                print(json.dumps(info, ensure_ascii=True))
            else:
                print(f"RTNQ {info['rtnq_version']}")
                print(f"Python {info['python']} ({info['python_executable']})")
                print(f"Runtime: {info['runtime_file']}")
                print(f"Installed distribution: {info['distribution_version'] or 'not found'}")
                print(f"Version match: {info['version_match']}")
                print(f"Platform: {info['platform']}")
                print(f"Virtual environment: {info['virtual_environment']}")
                print(f"Project: {info['project']['status']} ({info['project']['path']})")
            return 1 if info["project"]["status"] == "invalid" or info["version_match"] is False else 0
        if args.command == "studio" and args.epoch_database is not None:
            if (args.project != "." or args.enable_replay or args.enable_scenarios
                    or args.enable_corrections or args.enable_scheduler or args.allow_apply
                    or not 0 <= args.port <= 65535):
                raise ProjectError("Epoch inspection is read-only and cannot load a project or enable execution")
            from ._epoch_studio import EpochStudio
            try:
                epoch_studio = EpochStudio(args.epoch_database)
                if args.inspect:
                    print("STUDIO INSPECT: " + json.dumps(epoch_studio.overview(), ensure_ascii=True))
                else:
                    epoch_studio.serve(port=args.port)
            except Exception as exc:
                print(f"rtnq studio: {type(exc).__name__}: unable to inspect epoch database", file=sys.stderr)
                return 1
            return 0
        root, name = check_project(args.project)
        if args.command == "check":
            print(f"Project check passed: {name}")
            return 0
        # Use this interpreter, inherit stdio, and never invoke a shell.
        if args.command == "studio":
            child = [sys.executable, "-m", "rtnq.studio", "--port", str(args.port)]
            if args.inspect:
                child.append("--inspect")
            if args.enable_replay:
                child.append("--enable-replay")
            if args.enable_scenarios:
                child.append("--enable-scenarios")
            if args.enable_corrections:
                child.append("--enable-corrections")
            if args.enable_scheduler:
                child.append("--enable-scheduler")
            if args.allow_apply:
                child.append("--allow-apply")
        else:
            child = [sys.executable, str(root / "app.py")]
        returncode = subprocess.run(child, cwd=root).returncode
        return returncode if returncode >= 0 else 128 - returncode
    except (ProjectError, ConfigError, OSError, tomllib.TOMLDecodeError, SyntaxError, ValueError) as exc:
        print(f"rtnq: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
