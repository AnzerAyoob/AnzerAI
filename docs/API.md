# Public API contracts

- [Legacy receipt protocol v1](protocol-v1.md)
- [GitHub admission protocol v2](protocol-v2.md)
- [Lifecycle check protocol v3](protocol-v3.md)

## Inference v4

In GitHub mode, submit `POST /v4/inference` with the original run's OIDC bearer token and a JSON body containing `receipt_id`, `generation`, and optional `delay_seconds`. Generation takes `provider`, `model`, `max_output_tokens`, `timeout`, and optional `temperature`. Gemini and OpenRouter use the `AnzerAI-Provider-Key` HTTPS header. The mock provider uses no key. Inference model IDs must appear on the service allowlist.

The route returns the new job with HTTP 201 or the existing job with 200. A receipt can schedule one compatible job. Reusing a receipt with different preferences returns 409. It does not replace the credential.

Use `GET /v4/inference/{id}` to retrieve the job, provider and model, normalized request history, and a complete result or null. The result is time-limited. Access is scoped to the original verified run, actor and repository. Send `POST /v4/inference/{id}/cancel` with an empty body to cancel. Omit the provider key from either operation.

The only v4 job type is `inference_probe`. A result is untrusted text from a fixed connectivity prompt. The API contains no repository coding or tool operations. Errors use stable codes in `{"error":"code"}` responses. See [BYOK setup](BYOK.md).

## Repository analysis v5

Send POST /v5/analysis with the original workflow's OIDC bearer, receipt_id, generation, task, and context. The provider-key header uses the same HTTPS rules as v4. The versioned context contains declared repository identity, revision, and text files. Its declared scope must match the admitted task. Core labels the contents as caller-supplied.

GET /v5/analysis/{id} returns the job, provider/model, usage ledger, and an expiring structured result or null. POST /v5/analysis/{id}/cancel cancels with an empty body. Both require the same workflow identity. Core rechecks live authority for result retrieval. Invalid context or policy budgets return 400, scope or authorization mismatches return 403, foreign jobs return 404, and queue limits return 429. When enabled, submitted content is bounded separately from ordinary inference requests.

See [analysis commands and schema](ANALYSIS.md).

## Repository patch v6

Send `POST /v6/execution` with the original workflow's OIDC bearer, `receipt_id`, `generation`, `task`, and `context`. The body and provider-key rules match v5. Core validates the snapshot, approves the selected unprotected text files, asks the model for a strict unified diff, applies it only in a temporary workspace, then returns a bound artifact. The job type is `repository_patch`.

`GET /v6/execution/{id}` returns the job, provider/model, usage ledger, and an expiring artifact or null. `POST /v6/execution/{id}/cancel` cancels with an empty body. The artifact states `patch_applied`; it never claims the patch is verified or tested. Phase 6 does not create branches or pull requests and does not run repository code.

The client commands are:

~~~sh
python3.12 -m anzerai_client execute-github RECEIPT_ID --provider gemini --model MODEL --task "Fix the session regression" --context snapshot.json
python3.12 -m anzerai_client execution-github JOB_ID
python3.12 -m anzerai_client cancel-execution-github JOB_ID
~~~

## Verification and repair v7

When the workflow verification command fails on the proposed patch, send `POST /v7/repair` with the original workflow OIDC bearer and a JSON body:

- `receipt_id`: the admission receipt of the root job.
- `source_job_id`: the succeeded `repository_patch` job whose patch failed verification.
- `task`: the same task text as the root job.
- `context`: the same base snapshot as the root job.
- `failure`: bounded verification output. Core masks secret-like text and keeps the last bytes.
- `previous_patch`: the patch text of the source job.
- optional `delay_seconds`.

The `AnzerAI-Provider-Key` header carries the provider key again. Core reuses the source job's provider and model preferences. It checks that the task and snapshot match the source job, then asks the model for one complete replacement patch against the same base revision. The route returns a new `repository_patch` job with HTTP 201, or the same repair job with 200. Browse and cancel it with the v6 routes. Each source job has at most `max_repairs` repair children. The client command is `verify-github`. See [delivery](DELIVERY.md).

Errors use `{"error":"code"}`: unknown or foreign source jobs return 404, a changed task or snapshot returns 400 `invalid_request`, a missing or wrong key returns 400 `invalid_credential`, a source job that is not a succeeded patch returns 409 `submission_conflict`, and the repair limit returns 409 `repair_limit`.

## Issue delivery commands

Phase 8 adds local workflow commands that do not call Core directly for snapshot or delivery steps. `snapshot-write` builds `snapshot.json` from the current checkout; repeat `--skip PATH` to leave files out. `wait-execution-github` polls a v6 job and prints the final result document. `deliver-github` reads that document, applies the strict patch to baseline files fetched from GitHub at the base revision, verifies all recorded hashes, creates a branch and commit, and opens a pull request with `GITHUB_TOKEN`. See [issue trigger and delivery](DELIVERY.md).

## Task-file target

A GitHub workflow can submit `kind` `task` with a positive run number instead of an issue. Core admits it for `workflow_dispatch` and `push` events only, with run title `anzerai-v2:task:N`, the pinned workflow, an allowed actor role and the default branch. No issue or pull request is fetched. The job type and v5, v6 and v7 routes stay the same.

The local commands for a task file are:

~~~sh
python3.12 -m anzerai_client task-read --file anzerai-task.md --output task.txt
python3.12 -m anzerai_client submit-github --repository "$GITHUB_REPOSITORY" --kind task --number "$RUN_NUMBER"
python3.12 -m anzerai_client deliver-github JOB_ID --result result.json --summary anzerai-task.result.md --task-file anzerai-task.md
~~~

`task-read` validates the markdown path and 1900 byte limit, copies the prompt to `task.txt`, and prints the derived result file path. `deliver-github --summary PATH --task-file PATH` adds the result markdown and empties the task file in the pull request commit. See [task files](TASK_FILES.md).
