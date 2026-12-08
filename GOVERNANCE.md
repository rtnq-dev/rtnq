# RTNQ governance

RTNQ follows a founder-led governance model.

## Founder and project leadership

Dejan (GitHub: @DejanDj79) is the founder, current project
owner, project lead and initial maintainer of RTNQ.

## Ownership and responsibility

The project owner retains authority over scope, identity, licensing, repository administration, maintainer appointments and releases. Maintainers are responsible for review, technical direction within delegated authority, community moderation and security response. No new maintainers are appointed by this document.

## Project identity and branding

The official project identity includes:

- RTNQ (Rethink)
- The official RTNQ logo and visual identity
- The slogan "Code the way you think."
- The official domain rtnq.dev

The project owner manages the official project identity.
The Apache License 2.0 governs the licensed source code
and does not grant trademark rights except as expressly
provided by the license.

Independent projects and forks must not misrepresent
themselves as the official RTNQ project or imply
endorsement without authorization.

## Technical decisions

Use issues and pull requests for focused improvements. Record significant API, persistence, compatibility and architecture decisions in ADRs or RFCs, with alternatives, tradeoffs and evidence. Reviewers should prioritize correctness, simplicity, security and user benefit. A generated proposal is not an accepted decision without review.

## Integration and releases

Protect the default branch, require successful relevant hosted CI, and restrict administrative and release access.

External contributions require maintainer review.
While the owner is the sole maintainer, owner-authored
changes may be integrated without independent approval,
provided all required technical checks pass. Specific protection rules must be configured and verified before public contributions. Pre-1.0 APIs are unstable; storage format versions are independent of package versions. Document breaking changes and supported migrations. A green build is necessary evidence, not release authorization.

Only the owner may authorize public visibility and package publication. Prefer configured trusted publishing; no release credentials in source control or persistent development runners. Exact release artifacts, security reporting, attribution and CI must be reviewed before publication.

## Community

Follow [Contributing](CONTRIBUTING.md), [Code of conduct](CODE_OF_CONDUCT.md) and [Security](SECURITY.md). Ownership transfers, succession, delegated enforcement and additional maintainers require explicit decisions; no succession arrangement is implied by this policy.

Apache-2.0 was approved on 2026-11-29: [ADR-0006](docs/decisions/0006-license.md).
