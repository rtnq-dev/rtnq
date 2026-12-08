# Getting started

RTNQ 0.1.0a1 is an experimental alpha candidate for trusted local evaluation. Use Python 3.12 or later. Earlier runtime qualification covered Linux and Windows with Python 3.12, 3.13 and 3.14; the exact public source requires its own acceptance checks. RTNQ is not yet published to PyPI. The source installation below requires repository access until public opening. For reproducible evaluation, record the exact checked-out commit.

## Install on Linux

```sh
git clone https://github.com/rtnq-dev/rtnq.git
cd rtnq
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
rtnq --version
```

## Install on Windows

In PowerShell, from the repository checkout:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
rtnq --version
```

If activation is unavailable, use the virtual environment's python.exe and
rtnq.exe directly. Do not change machine-wide PowerShell policy merely to
activate an environment.

RTNQ has no third-party runtime dependencies. Building the package may
download build tools. Use only trusted source and an isolated environment.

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
