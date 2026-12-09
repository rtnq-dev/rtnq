# Security policy

RTNQ 0.1.0a1 is a publicly released experimental alpha, not a production-ready release. Its initial alpha boundary is trusted local development and evaluation using synthetic or non-sensitive data. Do not use it for safety-critical workloads or irreversible production operations.

## Vulnerability reporting

Report suspected vulnerabilities privately to security@rtnq.dev. Do not post credentials, private data or exploitable details in public issues. [GitHub private vulnerability reporting](https://github.com/rtnq-dev/rtnq/security/advisories/new) is also available through the official repository. No response-time commitment is established.

## Threat model and trust boundaries

Assets include live state, historical records, scenario data, credentials, effect intents, code versions, and build credentials. Threats include accidental effects during replay, unauthorized scenario application, stale writes, duplicate dispatch, tampered history, unsafe deserialization, persistent sensitive data, and compromised dependencies.

- RTNQ executes trusted Python. Actions, validators, derived expressions, policies, handlers and project imports can execute arbitrary code; temporal isolation is not a Python or operating-system sandbox.
- The local HTTP adapter and Studio bind to IPv4 loopback. Network-level Host and Origin checks, JSON mutation requests, request-size limits, restrictive browser headers and explicit Studio write permissions reduce particular risks; they are not authentication, authorization, complete CSRF protection or resource-exhaustion protection. Local processes can access the server. Do not expose it through a reverse proxy or tunnel, and keep GET handlers free of mutations.
- Studio replay, scenario, correction and scheduler capabilities are opt-in; applying live changes also requires explicit enablement. Inspection can reveal application data, even in read-only mode. A read-only interface does not make arbitrary imported project code read-only.
- SQLite journals use managed JSON, identity/format checks and transactions. These are not encryption, signatures, tamper-evident history, or qualification for arbitrary untrusted database files. Protect database files, backups and their directories using OS permissions; do not open untrusted files with the framework.
- External effects are explicitly claimed and dispatched. The runtime does not automatically retry running or uncertain claims; process interruption or loss of acknowledgement may leave the outcome unknown. Use provider-supported idempotency keys and explicitly reconcile evidence. No guarantee of at-least-once delivery or remote exactly-once execution is made.
- Configuration secret bindings are separate from ordinary settings and a declared environment variable may not supply both. This does not prevent a trusted program or different variables from copying the same secret. Diagnostic key-name masking is heuristic; free-text messages, values under unrecognized names and ordinary model responses may contain sensitive values. Do not store secrets in temporal data, effect payloads, logs or source code. Use explicit public field projections.
- Logical append-only history does not remove retention, erasure, encryption or access-control requirements. No legal-compliance guarantee is made.

## Development and CI

The public repository must have no access to persistent private runners. The [hosted-only CI workflow](.github/workflows/public-ci.yml) uses read-only permissions, pinned actions and no persisted checkout credentials. Never provide release credentials to pull-request jobs. Repository settings and runner access must be verified independently of workflow source.

This policy is not a security certification. Automated dependency checks, targeted source review and local acceptance tests cannot establish the absence of vulnerabilities.
