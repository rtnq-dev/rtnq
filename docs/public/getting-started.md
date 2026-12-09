# Getting started

RTNQ 0.1.0a1 is a publicly released experimental alpha for trusted local evaluation. Public CI qualification covered Linux and Windows with Python 3.12, 3.13 and 3.14. Python 3.12 is the teaching baseline. Install the exact version from [PyPI](https://pypi.org/project/rtnq/0.1.0a1/) or use the [GitHub release](https://github.com/rtnq-dev/rtnq/releases/tag/v0.1.0a1). Run these commands in a dedicated workspace.

## Install on Linux

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install rtnq==0.1.0a1
rtnq --version
```

## Install on Windows

In PowerShell, from a new workspace:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install rtnq==0.1.0a1
rtnq --version
```

If activation is blocked by policy, invoke `.\.venv\Scripts\python.exe` and
`.\.venv\Scripts\rtnq.exe` directly; do not change machine-wide policy just
for this environment.

The expected version is `RTNQ 0.1.0a1`. The runtime has no third-party Python
dependencies.

## Alternative: install from source

Clone the public repository and select the exact release tag for reproducible evaluation:

```sh
git clone https://github.com/rtnq-dev/rtnq.git
cd rtnq
git checkout v0.1.0a1
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
rtnq --version
```

On Windows use the environment creation and activation commands above instead,
then run `python -m pip install -e .` from the checkout. Building from source
may download build tools. Use only trusted source and an isolated environment.

## Create a project

From a workspace outside the framework checkout, with the environment active:

```sh
rtnq new my_application
cd my_application
rtnq doctor
rtnq check
rtnq run
```

The generated example uses memory state and produces:

```text
PAST TOTAL: 5000
LIVE TOTAL: 6000
SIMULATED TOTAL: 7500
REPLAY VERIFIED: 6000
```

The doctor command reports interpreter, version and project information;
check validates the project structure without executing its business logic.
Neither command guarantees that an application is correct or secure.

## Inspect your project

```sh
rtnq studio --inspect
rtnq studio
```

Studio is a trusted local inspection interface, read-only by default.
Imported project code can execute arbitrary Python. Keep it on loopback and
do not expose it publicly, via tunnels or reverse proxies. See the
[Studio guide](../guides/studio.md) for opt-in operations.

Next: [Your first time-native application](four-modes.md).
