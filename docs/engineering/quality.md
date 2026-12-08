# Engineering quality

Status: proposed release gates.

## Development loop

Specification or RFC -> reviewed decision -> implementation -> tests -> documentation -> review. A feature is not complete until behavior, failure cases, limitations and examples are documented. No test may be claimed passing unless executed.

## Test strategy

- Unit: serializers, type inference, revisions, clocks and state changes.
- Contract: memory and SQLite adapters must satisfy the same persistence interface tests.
- Integration: action transaction, rollback, effect outbox, scenario isolation, stale commit rejection, recovery.
- Generated sequence tests: seeded pseudo-random transactions are compared with an independent dictionary reference model, on memory and SQLite, including rollback, effect intent counts and reconstruction of every retained revision. Fixed seeds make failures reproducible; this is not exhaustive property testing.
- Regression: every reproduced defect gets a test. Test negative paths, nested mutable values, equal timestamps, invalid inputs and missing versions.
- Documentation: execute all examples labeled implemented. Draft examples are labeled and excluded until implemented.

## Continuous integration

Every pull request: check format/lint, unit/integration tests, package build, dependency audit when lockfiles exist, and doc links. Test the proposed supported Python versions after choosing a matrix. Protect main with passing checks and review where repository settings permit. CI should use least privileges, pinned action revisions, no secrets for untrusted contributions, and no publishing from pull-request jobs.

The proposed [Public CI workflow](../../.github/workflows/public-ci.yml) runs the dependency-free documentation checker, executable examples, cross-platform acceptance, distribution and Studio browser checks on GitHub-hosted runners. It uses read-only repository permissions, SHA-pinned actions and no persisted checkout credentials. Run the documentation check locally with `python3 tools/check_docs.py`. Hosted execution qualification is pending.

The proposed workflow checks documentation and executable examples, runs the standard-library unittest suite and installed-wheel checks on Linux and Windows with Python 3.12, 3.13 and 3.14, validates the source and wheel distributions, and exercises Studio in Chromium on Linux. Coverage and dependency auditing are separate release checks. Publishing remains disabled. Branch protection is a separate repository setting.

## Coverage

Use the repository root and an active development environment with RTNQ installed in editable mode:

```sh
python -m pip install -e .
python -m pip install -r requirements-dev.txt
python -m coverage erase
python -m coverage run -m unittest discover -s tests -v
python -m coverage combine
python -m coverage report -m
python -m coverage html
```

Open htmlcov/index.html for annotated source. The pinned development-only tool uses the configuration in pyproject.toml and instruments ordinary Python subprocesses (including CLI tests). Abrupt process exits may not flush coverage. Coverage includes Python in rtnq, not JavaScript, examples or test files. The baseline is measured on Linux; Windows correctness remains independently tested. No arbitrary fail-under threshold is imposed until a meaningful baseline is collected and reviewed. Coverage is not proof of correctness or safety.

## Studio browser tests

The separate browser suite uses Playwright and Chromium only in development. In an editable environment:

```sh
python -m pip install -r requirements-browser.txt
python -m playwright install chromium
python tools/test_studio_browser.py
```

Linux hosts may need playwright install --with-deps chromium. The suite starts disposable loopback servers and uses synthetic fixtures, real UI controls, bounded waits and explicit confirmations. It checks all nine sections, two viewport widths, replay, scenarios, corrections, scheduling, diagnostics, stale tabs and existing-database inspection. It is not a full cross-browser, visual or accessibility audit. The main unittest suite remains dependency-free.

## Performance evidence

Use deterministic synthetic fixtures, verify results, record the exact code revision and environment, and separate fixture creation from measured operations. Report dataset size, history length, warmups, raw samples and resource-measurement limits. Do not generalize narrow benchmark ratios to framework-wide speed or production capacity. Internal research tooling is not part of the initial public snapshot.

## Definition of done

Acceptance cases pass; errors are tested; public behavior documented; architecture decision updated if necessary; security effects assessed; compatibility and release notes reviewed. Avoid artificial coverage claims: meaningful behavior coverage matters more than line count.
