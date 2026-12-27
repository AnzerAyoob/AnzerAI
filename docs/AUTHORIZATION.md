# GitHub authorization

| Event | Issue | Pull request | Conditions |
| --- | --- | --- | --- |
| `workflow_dispatch`, first attempt | Open, unlocked issue | Open, unlocked same-repository pull request with a human author | Enrolled repository, approved workflow file content, authorized human actor |
| `issues` (labeled) or `issue_comment` (created), first attempt | Open, unlocked issue | Denied | Same repository, workflow, and actor checks; the run title must declare an issue target |
| Any other event, re-run, or non-default ref | Denied | Denied | A fresh dispatch on the approved ref is required |

The issue workflow events apply only when the approved pinned workflow declares them, such as the label name and comment prefix in the [example workflow](../examples/anzerai.yml). Core checks the run event, the run title `anzerai-v2:issue:N`, the actor permission and the live issue state. Core does not read the label name or comment text.

GitHub Actions attests the caller, repository, workflow, commit and run. Core uses GitHub's official OIDC issuer and signing keys, a fixed audience, and live GitHub App checks. Core reads `.github/workflows/anzerai.yml` at the run commit through the read-only GitHub App token and computes its Git blob SHA. It must equal the pinned blob SHA enrolled by the operator, so a normal default-branch commit keeps the pin valid while any workflow file edit needs a new pin. GitHub supplies the recorded run title through its Actions API, and Core requires it to match the request. The JSON request carries only a repository, kind, and number.

By default, Core accepts a personal repository owner with verified admin permissions or a repository administrator. An operator can opt in to GitHub's standard maintainer or write role per repository. Organization membership and external contributor status do not independently confer access. GitHub returns the effective repository role without distinguishing direct grants from organization or team grants. Read, triage, custom and unknown roles, missing identities, and GitHub bot accounts are denied.

For pull requests, GitHub must return both head and base in the same enrolled repository and a verifiable head commit. Fork PRs, deleted heads, foreign bases, and bot-authored PRs are denied. The receipt is bound to that head commit.

[GitHub workflow runs API](https://docs.github.com/en/rest/actions/workflow-runs) · [GitHub collaborator permissions](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user)
