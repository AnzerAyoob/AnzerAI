# Issue trigger and pull request delivery

Phase 8 connects the whole path. A label or comment on an issue starts the approved workflow. The workflow collects a snapshot, asks Core for a patch, waits for the result, verifies the patch, then creates a branch and a pull request in the same repository. A [markdown task file](TASK_FILES.md) starts the same path without an issue, adds a result markdown file to the pull request, and empties the task file.

~~~text
issue label / comment -> workflow -> bridge -> Core (snapshot, patch, hashes)
workflow -> test copy + verification command (temporary)
workflow -> Core repair request (bounded rounds, same base snapshot)
workflow <- result.json <- Core
workflow -> branch + commit + pull request (repository GITHUB_TOKEN)
~~~

## Triggers

The [example workflow](../examples/anzerai.yml) starts on four events:

- `workflow_dispatch` with an issue number or a `task_file` markdown path.
- `issues` with type `labeled`, when the label name is `anzerai`.
- `issue_comment` with type `created`, when the comment starts with `/anzerai fix`. Comments on pull requests are ignored.
- `push` to the default branch that changes the task file path (`anzerai-task.md` in the example).

The job runs only for the default branch, a non-fork repository, the first run attempt, and for comments that start with the exact command text. The workflow file in the approved default-branch revision is the pinned policy, so edit both the workflow and the Core pin together.

Core admits these events only when the GitHub actor has an allowed repository role, the workflow and run match, and the target is an open, unlocked issue. For `issues` and `issue_comment` the run title must declare an issue target. Core reads the run title and live GitHub state, not the comment text or label name. The pinned workflow controls those filters.

For `push` and for a dispatch with a task file, the run title declares `anzerai-v2:task:RUN_NUMBER`. Core admits the run only on the default branch and needs no issue or pull request target. The workflow pins the path filter and the client reads the markdown file; Core treats the task text like an issue body. A push that only empties the task file exits without a Core job. See [task files](TASK_FILES.md).

## Workflow steps

1. `snapshot-write` collects up to 120 eligible text files (16 KiB each, 192 KiB total) from the checked-out repository revision and writes `snapshot.json`. Private paths, binary files, oversized files and obvious secret patterns are skipped.
2. `submit-github` admits the issue and returns a receipt ID.
3. `execute-github` submits the patch job with the provider key. The task is the issue title and body, cut to 1900 bytes.
4. `wait-execution-github` polls until the job reaches `succeeded`, `failed`, `cancelled` or `expired`. It writes the result document to `result.json` and exits nonzero unless the job succeeded.
5. `verify-github` (optional, when the repository variable `ANZERAI_VERIFY_COMMAND` is set) copies the checkout to a temporary directory outside the repository, applies the patch to that copy, and runs the verification command with a timeout. The command gets a small clean environment without `ANZERAI_*`, `GITHUB_*` or `ACTIONS_*` values. If it fails, the client sends the bounded, masked output to Core as a repair request and waits for the replacement patch. Each round patches and tests a fresh copy from the same base revision. The step writes the final result document and a `verification.json` report, and exits nonzero when verification still fails. The checked-out files are not changed.
6. `deliver-github` checks the result document, applies the strict patch to each baseline file fetched at the base revision, and compares SHA-256 hashes with the Core artifact. If verification ran, it also checks the report matches the final job and repair round. It then creates one commit and a new branch `anzerai/issue-N-<job8>`, and opens a pull request against the default branch with `Fixes #N`. For a task-file job the branch is `anzerai/task-N-<job8>`, the title is `AnzerAI: task #N`, the body has no `Fixes` line, and `--summary` adds the result markdown file and empties the task file in the same commit. It never merges.

## Delivery checks

- The result must belong to the requested job, the same repository, an `issue` job, and a `succeeded` status.
- Only paths listed in `approved_paths` may change. Workflow, `.git` and private paths are rejected again on the client.
- Each file at the base revision must match the snapshot baseline hash recorded by Core. A stale or edited snapshot stops delivery before any write.
- The patched text must match the recorded after-hash and the patch digest.
- An existing branch with the same name stops delivery.
- A `verification.json` report must say `passed`, match the final job and be signed by a successful last attempt. If it reports repair rounds, the artifact must record the same round. Delivery refuses a report that does not match.
- The GitHub token is sent only to `api.github.com` with redirects disabled and is never printed.

## Verification and repair limits

- The verification command comes from the repository variable `ANZERAI_VERIFY_COMMAND`, not from the issue or the model output. Only repository admins can set it.
- A failing command can trigger at most `max_repairs` repair jobs per source patch (Core default 2, maximum 4; the example workflow asks for 2 rounds). Each round is one more provider request with the developer's key and the same base snapshot.
- Core never runs repository code. Verification runs repository code on the GitHub-hosted runner inside the temporary copy. Treat that step as untrusted code: keep the job on a hosted runner, do not add other secrets to that step, and remember the step itself holds the bridge and provider keys to call Core for repairs. The client removes secrets from the command environment, but this is not a hard sandbox.
- If verification fails after all repair rounds, the workflow stops before `deliver-github` and no pull request is opened.

## Repository settings

Add these GitHub Actions secrets and variables once:

| Name | Kind | Value |
| --- | --- | --- |
| `ANZERAI_API_KEY` | secret | Bridge API key for this repository |
| `ANZERAI_PROVIDER_API_KEY` | secret | Your Gemini or OpenRouter key |
| `ANZERAI_PROVIDER` | variable | `gemini` or `openrouter` |
| `ANZERAI_MODEL` | variable | An approved model ID |
| `ANZERAI_VERIFY_COMMAND` | variable | Optional shell command that tests the patch, for example `python3 -m unittest discover -s tests` |

| `ANZERAI_TASK_FILE` | variable | Optional markdown task file path for task-file runs, for example `anzerai-task.md` |

The job needs `contents: write`, `pull-requests: write` and `id-token: write`. Keep the job on a GitHub-hosted runner and pin the public client commit. The job reads repository files for the snapshot. It runs repository code only in the optional verification step, on a temporary copy with a clean environment. The provider key is exposed only to the submit and verification steps; the `GITHUB_TOKEN` is exposed only to the delivery step.

## Limits

- Delivery supports issue and task-file targets. Pull request targets still use manual dispatch and admission only.
- A task-file run adds one result markdown file next to the task file. The path must be a valid markdown path and must not collide with a patched file. The task file is emptied in the pull request so the default branch is ready for the next prompt after merge.
- Without `ANZERAI_VERIFY_COMMAND`, the patch is validated against a caller-built snapshot and hashes, not tested. Review the pull request before merging.
- A passing verification command is evidence from the repository's own command, not a guarantee. Review every pull request before merging.
- Core pins the approved `.github/workflows/anzerai.yml` file by its Git blob SHA. Normal commits on the default branch keep the pin valid. Any edit to that workflow file needs a new pin from the operator.
- Branch protection that blocks `github-actions` or requires specific checks applies as usual to the pull request.

See [setup](SETUP.md), [security](SECURITY.md), and the [API contracts](API.md).
