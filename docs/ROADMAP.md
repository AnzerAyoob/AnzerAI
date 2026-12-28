# AnzerAI roadmap

| Phase | Status | Scope |
| --- | --- | --- |
| 0. Repository audit | Complete | Reviewed the public draft and recorded the public/private architecture. |
| 1. Core foundation | Complete locally | Versioned client intake and SQLite receipts on local feature branches. |
| 2. GitHub identity and authorization | Complete locally | GitHub OIDC, repository and actor authorization, event binding, fork protection, and workflow file content pins (blob SHA). Live GitHub Actions-to-Core validation is pending. |
| 3. Authorized job lifecycle | Complete locally | Separate lifecycle jobs, SQLite queue and attempt history, worker reauthorization, fenced leases, retries, and cooperative cancellation. Verification uses offline fixtures. |
| 4. AI provider abstraction and BYOK | Complete locally | Gemini and OpenRouter adapters, encrypted job-scoped keys, normalized usage and inference probes. Live provider smoke tests are pending. |
| 5. Repository analysis and planning engine | Complete locally | Versioned caller snapshots, deterministic inventory and selection, validated evidence-grounded plans, and offline worker/API tests. |
| 6. Controlled coding tools and isolated execution | Complete locally | Strict patch validation and isolated temporary-workspace application (API v6). Branch and pull request delivery is Phase 8; end-to-end validation is Phase 10. |
| 7. Testing and self-repair | Complete locally | Workflow verification command on a temporary copy, bounded repair rounds against the same base snapshot (API v7), and verification records in delivery. Live GitHub validation is pending. |
| 8. GitHub delivery | Complete locally | Issue label and comment triggers admitted by Core, bounded workflow snapshot builder, polling wait command, and branch, commit, and pull request delivery with `GITHUB_TOKEN`. Live GitHub validation is pending. |
| 9. Markdown task files | Complete locally | A repository markdown file holds the prompt; a push or manual dispatch admits a `task` target, and delivery commits a result markdown file next to the task file and empties the task file in the pull request. Live GitHub validation is pending. |
| 10. End-to-end and security validation | Complete locally | Offline roundtrip covers the markdown task-file flow from task read and snapshot to patch, verification and one bounded repair through the public client CLI. Live GitHub validation is pending. |
| 11. Deployment readiness | Complete locally | Single-host deployment and onboarding runbook for Core, worker, bridge, HTTPS tunnel and one enrolled repository. Hosting and release checks are pending. |

This roadmap records local development status. See the [architecture decision](CORE_ARCHITECTURE.md) and [Phase 0 audit](REPOSITORY_AUDIT.md).
