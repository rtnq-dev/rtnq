"""Check required foundation files and relative Markdown links (stdlib only)."""
from pathlib import Path
import re

root = Path(__file__).resolve().parents[1]
required = ["LICENSE", "README.md", "ROADMAP.md", "SECURITY.md", "CONTRIBUTING.md",
            "GOVERNANCE.md", "CHANGELOG.md", "docs/specification/core-v0.1.md",
            "docs/specification/state-timeline.md", "docs/decisions/README.md",
            "docs/decisions/0006-license.md", "docs/specification/scenario-api-v0.1.md",
            "docs/decisions/0008-scenario-commit.md", "docs/decisions/0009-effect-intents.md",
            "docs/specification/effect-api-v0.1.md", "docs/specification/storage-api-v0.1.md",
            "docs/decisions/0010-sqlite-storage.md", "docs/specification/model-api-v0.1.md",
            "docs/decisions/0011-model-api.md", "docs/specification/derived-api-v0.1.md",
            "docs/decisions/0012-derived-fields.md", "docs/specification/replay-api-v0.1.md",
            "docs/decisions/0013-replay-verification.md", "docs/specification/correction-api-v0.1.md",
            "docs/decisions/0014-correction-reconciliation.md", "docs/decisions/0015-package-cli.md",
            "docs/guides/getting-started.md", "pyproject.toml",
            "docs/specification/lifecycle-api-v0.1.md", "docs/decisions/0016-application-lifecycle.md",
            "docs/specification/config-api-v0.1.md", "docs/decisions/0017-configuration.md",
            "docs/specification/query-api-v0.1.md", "docs/decisions/0018-query-engine.md",
            "docs/specification/validation-api-v0.1.md", "docs/decisions/0019-validation.md",
            "docs/specification/scheduler-api-v0.1.md", "docs/decisions/0020-scheduler.md",
            "docs/specification/logging-api-v0.1.md", "docs/decisions/0021-logging.md",
            "docs/specification/web-api-v0.1.md", "docs/decisions/0022-web-adapter.md",
            "examples/time_store/README.md", "examples/time_store/app.py", "examples/time_store/index.html",
            "docs/guides/studio.md", "docs/decisions/0024-studio-inspection.md",
            "src/rtnq/studio.py", "src/rtnq/studio.html"]
errors = [f"Missing: {name}" for name in required if not (root / name).is_file()]
docs = sorted(root.rglob("*.md"))
for doc in docs:
    for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", doc.read_text(encoding="utf-8")):
        target = link.split("#", 1)[0]
        if not target or "://" in target or target.startswith("mailto:"):
            continue
        if not (doc.parent / target).exists():
            errors.append(f"{doc.relative_to(root)}: missing target {target}")
if errors:
    raise SystemExit("\n".join(errors))
print(f"PASS: {len(required)} required files and relative links in {len(docs)} Markdown files")
