"""Build a wheel, install offline into a fresh venv, and exercise its console script."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def run(args, cwd, env):
    return subprocess.run([str(arg) for arg in args], cwd=cwd, env=env,
                          check=True, text=True, encoding="utf-8",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=180).stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, help="Test an already built wheel without rebuilding it")
    args = parser.parse_args(argv)
    supplied_wheel = args.wheel.resolve(strict=True) if args.wheel else None
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONIOENCODING"] = "utf-8"
    with TemporaryDirectory(prefix="rtnq-package-") as temp:
        work = Path(temp)
        if supplied_wheel is None:
            wheels = work / "wheels"
            print(run([sys.executable, "-m", "pip", "wheel", "--no-deps",
                       "--wheel-dir", wheels, ROOT], work, env))
            wheel, = wheels.glob("rtnq-*.whl")
        else:
            wheel = supplied_wheel
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            assert "rtnq/cli.py" in names
            assert "rtnq/correction.py" in names
            assert "rtnq/studio.py" in names
            assert "rtnq/studio.html" in names
            assert any(n.endswith("/licenses/LICENSE") for n in names)
        target = work / "venv"
        venv.EnvBuilder(with_pip=True).create(target)
        scripts = target / ("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        cli = scripts / ("rtnq.exe" if os.name == "nt" else "rtnq")
        print(run([python, "-m", "pip", "install", "--no-index", "--no-deps", wheel], work, env))
        version = run([cli, "--version"], work, env).strip()
        expected = run([python, "-c", "import importlib.metadata as m; from rtnq import __version__; assert m.version('rtnq') == __version__; print(__version__)"], work, env).strip()
        assert version == f"RTNQ {expected}"
        print(version)
        print(run([cli, "new", "my_application"], work, env))
        project = work / "my_application"
        print(run([cli, "check"], project, env))
        output = run([cli, "run"], project, env)
        print(output)
        for line in ("PAST TOTAL: 5000", "LIVE TOTAL: 6000",
                     "SIMULATED TOTAL: 7500", "REPLAY VERIFIED: 6000"):
            assert line in output
        inspected = run([cli, "studio", "--inspect"], project, env)
        print(inspected)
        import json
        overview = json.loads(inspected.split("STUDIO INSPECT: ", 1)[1])
        assert overview["revision"] == 2 and overview["records"] == 1
        assert overview["read_only"] is True
        print(run([cli, "new", "modular_demo", "--template", "modular"], work, env))
        modular = work / "modular_demo"
        diagnostics = json.loads(run([cli, "doctor", "--json"], modular, env))
        assert diagnostics["version_match"] is True
        assert diagnostics["project"]["status"] == "valid"
        assert Path(diagnostics["runtime_file"]).resolve().is_relative_to(target.resolve())
        print(run([cli, "run"], modular, env))
        overview = json.loads(run([cli, "studio", "--inspect"], modular, env).split("STUDIO INSPECT: ", 1)[1])
        assert overview["revision"] == 2 and overview["actions"] == 2
        print(run([python, "-m", "unittest", "discover", "-s", "tests", "-v"], modular, env))
        print("PACKAGE SMOKE: PASS")


if __name__ == "__main__":
    main()
