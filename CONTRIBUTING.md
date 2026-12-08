# Contributing to RTNQ

Thank you for helping improve RTNQ. We prioritize correctness, simplicity, clear temporal contracts and evidence over feature count.

This policy applies to contributions to the official RTNQ project after the repository is opened to the public.

## Before writing code

- Use English in repository discussions and contributions.
- For bugs, describe the expected and actual behavior, Python version, operating system, RTNQ version or commit, and a minimal synthetic reproducer.
- Discuss significant API, storage-format, replay or correction changes before implementation. Record accepted design decisions in an ADR or RFC.
- Follow the [code of conduct](CODE_OF_CONDUCT.md). Report security issues privately according to [SECURITY.md](SECURITY.md), never in a public issue.

## Local checks

Create an isolated environment using [Getting started](docs/guides/getting-started.md). From the checkout:

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
python tools/check_docs.py
python tools/check_public_examples.py
python tools/smoke_package.py
```

For changes to Studio, install the development browser requirements and Chromium:

```sh
python -m pip install -r requirements-browser.txt
python -m playwright install chromium
python tools/test_studio_browser.py
```

On Linux, Chromium may also need system dependencies (see the hosted CI workflow). Keep test data synthetic. Do not introduce real credentials or customer data.

## Pull requests

Keep changes focused. Explain motivation and limitations; include regression tests and documentation for behavior changes. For temporal changes, explicitly consider live, replay, scenario, correction, stale-state and effect behavior. Document compatibility implications, including storage formats. Do not reduce or bypass checks just to get a green build.

Use a feature branch or fork, open a pull request, respond to review, and wait for maintainer approval. Public CI is designed to run on GitHub-hosted infrastructure only. Do not request private runner or release credential access.

## Rights and attribution

Contributions are subject to the [Apache License 2.0](LICENSE), including its contribution terms. Submit only material you have permission to contribute under those terms. Identify copied or adapted material, its origin and applicable license and preserve required notices. Review generated code as carefully as handwritten code. No separate contributor license agreement (CLA) or mandatory Developer Certificate of Origin (DCO) sign-off is required.

See [quality standards](docs/engineering/quality.md) and [governance](GOVERNANCE.md).
