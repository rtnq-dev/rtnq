"""Execute teaching examples and exact persistence snippets (stdlib only)."""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
ENV = dict(os.environ, PYTHONPATH=str(ROOT / "src"))

CASES = (
    ("examples/first_temporal_application_compact.py",
     "CORRECT applied R3: revenue=240; original R2 revenue=200"),
    ("examples/public/balance_ledger.py",
     "Ledger: original balances 7500/2500; corrected 9500/2500"),
    ("examples/public/order_workflow.py",
     "Orders: fulfilled 3; live available 7; hypothetical available 5"),
    ("examples/scenario_basics.py", "STALE SCENARIO: rejected"),
    ("examples/correction_basics.py", "ORIGINAL HISTORY: 300"),
    ("examples/scheduler_basics.py", "DUPLICATE RUNS: 0"),
)


def run(path, *, cwd=ROOT):
    result = subprocess.run([sys.executable, str(path)], cwd=cwd, env=ENV,
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(f"{path}: {result.stdout}\n{result.stderr}")
    return result.stdout


def main():
    for relative, expected in CASES:
        output = run(ROOT / relative)
        assert expected in output.splitlines(), (relative, output)
        print("PASS:", relative)
    guide = (ROOT / "docs/public/persistence.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)\n```", guide, re.DOTALL)
    assert len(blocks) == 3, "Persistence guide must have three Python blocks"
    with TemporaryDirectory(prefix="rtnq-docs-") as folder:
        path = Path(folder)
        for name, source in zip(("inventory.py", "initialize.py", "reopen.py"), blocks):
            (path / name).write_text(source + "\n", encoding="utf-8")
        run(path / "initialize.py", cwd=path)
        run(path / "reopen.py", cwd=path)
    print("PASS: exact persistence guide snippets in separate processes")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)\n```", readme, re.DOTALL)
    assert len(blocks) == 1, "README must have one complete Python example"
    with TemporaryDirectory(prefix="rtnq-readme-") as folder:
        path = Path(folder)
        script = path / "readme_example.py"
        script.write_text(blocks[0] + "\n", encoding="utf-8")
        run(script, cwd=path)
    print("PASS: exact README four-mode example")
    tutorial = (ROOT / "docs/public/four-modes.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)\n```", tutorial, re.DOTALL)
    assert len(blocks) == 5, "Four-mode guide must have five Python blocks"
    with TemporaryDirectory(prefix="rtnq-docs-four-") as folder:
        path = Path(folder)
        script = path / "tutorial.py"
        script.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
        run(script, cwd=path)
    print("PASS: exact four-mode tutorial snippets")


if __name__ == "__main__":
    main()
