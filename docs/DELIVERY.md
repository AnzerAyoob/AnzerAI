# Issue trigger and pull request delivery

Phase 8 connects the whole path. A label or comment on an issue starts the approved workflow. The workflow collects a snapshot, asks Core for a patch, waits for the result, then creates a branch and a pull request in the same repository.

~~~text
issue label / comment -> workflow -> bridge -> Core (snapshot, patch, hashes)
workflow <- result.json <- Core
workflow -> branch + commit + pull request (repository GITHUB_TOKEN)
~~~

## Triggers

The [example workflow](../examples/anzerai.yml) starts on three events:

- `workflow_dispatch` with an issue number.
- `issues` with type `labeled`, when the label name is `anzerai`.
- `issue_comment` with type `created`, when the comment starts with `/anzerai fix`. Comments on pull requests are ignored.

The job runs only for the default branch, a non-fork repository, the first run attempt, and for comments that start with the exact command text. The workflow file in the approved default-branch revision is the pinned policy, so edit both the workflow and the Core pin together.

Core admits these events only when the GitHub actor has an allowed repository role, the workflow and run match, and the target is an open, unlocked issue. For `issues` and `issue_comment` the run title must declare an issue target. Core reads the run title and live GitHub state, not the comment text or label name. The pinned workflow controls those filters.

## Workflow steps

1. `snapshot-write` collects up to 120 eligible text files (16 KiB each, 192 KiB total) from the checked-out repository revision and writes `snapshot.json`. Private paths, binary files, oversized files and obvious secret patterns are skipped.
2. `submit-github` admits the issue and returns a receipt ID.
3. `execute-github` submits the patch job with the provider key. The task is the issue title and body, cut to 1900 bytes.
4. `wait-execution-github` polls until the job reaches `succeeded`, `failed`, `cancelled` or `expired`. It writes the result document to `result.json` and exits nonzero unless the job succeeded.
5. `deliver-github` checks the result document, applies the strict patch to each baseline file fetched at the base revision, and compares SHA-256 hashes with the Core artifact. It then creates one commit and a new branch `anzerai/issue-N-<job8>`, and opens a pull request against the default branch with `Fixes #N`. It never merges.

## Delivery checks

- The result must belong to the requested job, the same repository, an `issue` job, and a `succeeded` status.
- Only paths listed in `approved_paths` may change. Workflow, `.git` and private paths are rejected again on the client.
- Each file at the base revision must match the snapshot baseline hash recorded by Core. A stale or edited snapshot stops delivery before any write.
- The patched text must match the recorded after-hash and the patch digest.
- An existing branch with the same name stops delivery.
- The GitHub token is sent only to `api.github.com` with redirects disabled and is never printed.

## Repository settings

Add these GitHub Actions secrets and variables once:

| Name | Kind | Value |
| --- | --- | --- |
| `ANZERAI_API_KEY` | secret | Bridge API key for this repository |
| `ANZERAI_PROVIDER_API_KEY` | secret | Your Gemini or OpenRouter key |
| `ANZERAI_PROVIDER` | variable | `gemini` or `openrouter` |
| `ANZERAI_MODEL` | variable | An approved model ID |

The job needs `contents: write`, `pull-requests: write` and `id-token: write`. Keep the job on a GitHub-hosted runner and pin the public client commit. The job reads repository files for the snapshot but never runs repository code. The provider key is exposed only to the submit step; the `GITHUB_TOKEN` is exposed only to the delivery step.

## Limits

- Delivery supports issues only. Pull request targets still use manual dispatch and admission only.
- The patch is validated against a caller-built snapshot and hashes, not tested. Review the pull request before merging.
- Core pins the approved `.github/workflows/anzerai.yml` file by its Git blob SHA. Normal commits on the default branch keep the pin valid. Any edit to that workflow file needs a new pin from the operator.
- Branch protection that blocks `github-actions` or requires specific checks applies as usual to the pull request.

See [setup](SETUP.md), [security](SECURITY.md), and the [API contracts](API.md).
