# Getting started with RTNQ

RTNQ 0.1.0a1 is a publicly released experimental alpha for trusted local development. Python 3.12 is the established baseline. Public CI qualification covered Linux and Windows with Python 3.12, 3.13 and 3.14. Install from [PyPI](https://pypi.org/project/rtnq/0.1.0a1/) in a dedicated workspace, or use the exact release source for evaluation.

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

## Create and run an application

From a workspace outside the framework checkout (keep the environment active):

```sh
rtnq new my_application
cd my_application
rtnq check
rtnq run
```

Expected output of the generated example:

```text
PAST TOTAL: 5000
LIVE TOTAL: 6000
SIMULATED TOTAL: 7500
REPLAY VERIFIED: 6000
```

The template uses fresh memory state on each run. It loads start_price from the settings table in rtnq.toml; see [Configuration API](../specification/config-api-v0.1.md). Edit app.py to experiment.
See [Model API](../specification/model-api-v0.1.md),
[Replay API](../specification/replay-api-v0.1.md) and
[Storage API](../specification/storage-api-v0.1.md) for optional persistence.

## Your first time-native application

Follow [the four-mode walkthrough](first-temporal-application.md) for a complete inventory example using one versioned business action. It demonstrates replay without another live sale, isolated simulation, and append-only correction of a historical price.

## CLI contract

- rtnq --version and rtnq --help display version and available commands.
- rtnq new NAME creates a new directory in the current working directory.
  Names use lowercase ASCII letters, digits, underscores and hyphens, start
  with a letter, and cannot be reserved Windows device names. Existing
  destinations are never overwritten. I/O failures may leave a partial
  directory for inspection.
- rtnq check validates rtnq.toml format 1, checks configuration structure (not environment secrets) and compiles app.py without executing
  the app. It does not validate business logic or guarantee safe code.
- rtnq run checks the project, then executes app.py in a child process with
  the same Python interpreter and project working directory. It propagates
  the child exit status (signals use conventional 128+signal status).
  Both commands accept --project PATH; default is the current directory.
- rtnq studio loads a trusted project for local inspection; --inspect prints
  an overview instead of starting the local server.
- python -m rtnq provides the equivalent entry point.
- Only run trusted local code. No sandbox, automatic dependency installation,
  hot reload, production web server or authentication yet. Generated apps use app.launch(main); see [Lifecycle API](../specification/lifecycle-api-v0.1.md).

## RTNQ Studio

Run `rtnq studio` inside a newly generated project to inspect its timeline and
registered models. See [Studio guide](studio.md) for project loading, CLI
options and inspection boundaries.

## Develop the framework

From the repository root in the active environment:

```sh
python -m unittest discover -s tests -v
python tools/check_docs.py
python tools/smoke_package.py
```

The smoke test builds a wheel and installs it into a temporary fresh
environment without accessing a package index for installation. Building
may require downloading build dependencies. Nothing is uploaded.

## Local HTTP applications

The [Web API](../specification/web-api-v0.1.md) provides an experimental loopback-only development server via app.serve(). The default generated project remains a terminal demo. The checkout example examples/web_basics.py can be run with Python after installation. Do not expose this server to untrusted clients.

## Modular application template and environment diagnostics

```sh
rtnq new my_store --template modular
cd my_store
rtnq doctor
rtnq check
rtnq run
python -m unittest discover -s tests -v
rtnq studio --inspect
```

The default simple template is unchanged. The modular template keeps the root app.py as a thin entry point and places models, versioned actions, an explicit application factory and demo in application/. A generated test lives in tests/. It uses strict inferred types, field rules, explicit action-based seeding and opt-in web projections. Each execution builds fresh memory state. It is a terminal demo, not a deployed web application. The manifest layout = "modular" opts into static compilation of Python sources in application/, with required files and no symlinked source files; checks do not import code, validate dependencies, or execute tests. Existing format-1 manifests without layout remain simple. The generated package name application is fixed and independent of the project directory name. Studio uses the same root entry factory and explicitly seeds its own separate state.

rtnq doctor (optionally --project PATH or --json) reports the active interpreter, imported RTNQ source path, runtime and installed distribution versions, their match when metadata is available, OS, virtual environment and static project status. Missing manifest is an absent project, not an error; invalid manifest/source or a detected version mismatch returns 1. No environment secrets or source contents are printed and project code is not executed. Paths may reveal local account/directory names; review before sharing. Matching version strings do not establish an exact Git commit or trusted installation. Pin source dependencies by commit for reproducible builds. No package downloads, dependency resolution, production server or public release implied.
