# GitHub workflow setup

Use the [example workflow](../examples/anzerai.yml) after the Core operator provides an HTTPS service origin and a reviewed public client commit is reachable on GitHub. With the [public bridge](BRIDGE.md), the origin is the bridge address.

1. Copy the example to `.github/workflows/anzerai.yml` in the target repository. Set `ANZERAI_API_URL` and pin `ANZERAI_CLIENT_SHA` to the reviewed 40-character commit SHA. Keep the input names and the `run-name` expression intact.
2. Add repository variables `ANZERAI_PROVIDER` (`gemini` or `openrouter`) and `ANZERAI_MODEL` (an approved model ID). Add the secret `ANZERAI_PROVIDER_API_KEY` with your provider key. When the operator uses the bridge, add the secret `ANZERAI_API_KEY` with your bridge key. Optionally add the repository variable `ANZERAI_VERIFY_COMMAND` with a shell command that tests a patch, such as `python3 -m unittest discover -s tests`. Optionally add `ANZERAI_TASK_FILE` with the markdown task file path for manual runs; the default is `anzerai-task.md`.
3. Put the workflow on the protected default branch. Have the Core operator enroll the repository, GitHub App installation, numeric owner and repository IDs, and the workflow file blob SHA (`git hash-object .github/workflows/anzerai.yml`). Normal commits on the default branch keep this pin valid. Any edit to the workflow file needs a new pin.
4. Trigger work in one of five ways:
   - In GitHub Actions, open **AnzerAI** and run it with an issue number.
   - In GitHub Actions, open **AnzerAI** and run it with a markdown `task_file` path.
   - Add the label `anzerai` to an open issue.
   - Comment `/anzerai fix` on an open issue.
   - Commit a change to the markdown task file on the default branch (`anzerai-task.md` in the example). See [task files](TASK_FILES.md).

The actor must hold the allowed repository role (owner or admin by default). See [authorization](AUTHORIZATION.md).

The job requests `id-token: write`, `contents: write` and `pull-requests: write`. It reads the repository at the run revision to build a bounded snapshot, submits the job to the service, waits for the patch result, optionally verifies the patch and requests bounded repairs, and opens a pull request. It does not merge. Repository code runs only in the optional verification step, on a temporary copy with a clean environment. The provider key is exposed only to the submit and verification steps; the `GITHUB_TOKEN` is exposed only to the delivery step. See [delivery](DELIVERY.md).

The CLI commands in the job are:

~~~sh
python3.12 -m anzerai_client snapshot-write --repository "$GITHUB_REPOSITORY" --repository-id "$REPOSITORY_ID" --owner-id "$OWNER_ID" --revision "$REVISION" --output snapshot.json
python3.12 -m anzerai_client task-read --file "$TASK_FILE" --output task.txt
python3.12 -m anzerai_client submit-github --repository "$GITHUB_REPOSITORY" --kind issue --number "$ISSUE_NUMBER"
python3.12 -m anzerai_client execute-github RECEIPT_ID --provider "$PROVIDER" --model "$MODEL" --max-output-tokens 2048 --timeout 60 --task "$TASK" --context snapshot.json
python3.12 -m anzerai_client wait-execution-github JOB_ID --timeout-seconds 900 --poll-seconds 3 > result.json
python3.12 -m anzerai_client verify-github JOB_ID --result result.json --snapshot snapshot.json --task-file task.txt --source . --verify-command "$ANZERAI_VERIFY_COMMAND" --max-rounds 2 --output result.json --report verification.json
python3.12 -m anzerai_client deliver-github FINAL_JOB_ID --result result.json --verification verification.json
~~~

For a task-file run, use `task-read`, submit with `--kind task --number "$RUN_NUMBER"`, and pass `--summary "$RESULT_FILE" --task-file "$TASK_FILE"` to `deliver-github`. Use `--skip` on `snapshot-write` for the task file, the result file, and the `task.txt` and `task.json` helper files. See [task files](TASK_FILES.md).

The example workflow asks for 2048 output tokens and a provider timeout of 60 seconds. The Core operator must enable patch generation and allow these limits. If Core rejects the request with `invalid_inference_config` or `execution_unavailable`, ask the operator to check the execution and inference limits.

`verify-github` is optional. Without `ANZERAI_VERIFY_COMMAND`, skip it and use the original `JOB_ID`.

Common workflow errors: `401 unauthorized` from the bridge means `ANZERAI_API_KEY` is missing or wrong. `403 forbidden` at submit means the actor role, workflow pin, run title, default branch, or App installation does not match the enrollment. `403 model_not_allowed` means `ANZERAI_MODEL` is not on the Core allowlist. `400 invalid_credential` means the provider key is missing or has the wrong format. `429` means the queue or bridge rate limit is full; wait and retry. `409 submission_conflict` means the same run was submitted with different inputs; start a new run.

For admission-only or pull request checks, use the earlier commands: `submit-github` with `--kind pull_request` from a manual dispatch, then `enqueue-github`, `job-github`, or `cancel-github`. See [protocol v3](protocol-v3.md), [API](API.md), and the [local development protocol](protocol-v1.md).

[GitHub OIDC reference](https://docs.github.com/en/actions/reference/security/oidc) · [Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
