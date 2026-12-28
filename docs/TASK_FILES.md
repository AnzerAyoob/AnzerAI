# Work from a markdown task file

A repository can run AnzerAI without an issue. Save a markdown file in the repository, write the prompt inside it, and AnzerAI reads the file, completes the task, adds a result markdown file to the pull request, and empties the prompt file.

~~~text
task file (prompt) -> workflow -> bridge -> Core (snapshot, patch, hashes)
workflow -> test copy + verification command (temporary)
workflow -> Core repair request (bounded rounds, same base snapshot)
workflow -> branch + commit + pull request with the result markdown file
task file -> emptied in the pull request
~~~

## Task file

Copy [the task template](../examples/anzerai-task.md) into your repository with the name you prefer, for example `anzerai-task.md` or `docs/fix-login.md`. Write the prompt inside the file in plain words.

- The file must be UTF-8 markdown below the repository root. Keep it between 1 and 1900 bytes.
- Do not put secrets in it. The prompt goes to Core and then to your provider.
- Do not use `.github`, private folders, or names that contain `secret`, `credential`, `keyring` or `service-account`.
- The client skips the task file and its result file when it builds the snapshot, so the model cannot edit either one.

The result file sits next to the task file. Its name is the task file name with `.result.md` in place of `.md`. For example, `docs/fix-login.md` gives `docs/fix-login.result.md`.

## Triggers

The [example workflow](../examples/anzerai.yml) starts a task job in two ways:

1. **Push:** a commit to the default branch that changes the path in `on.push.paths`. The example uses `anzerai-task.md`. To use another name for push runs, change that path in your workflow copy, set the repository variable `ANZERAI_TASK_FILE` to the same path, and ask the Core operator to pin the new workflow file.
2. **Manual run:** open **AnzerAI** in GitHub Actions, leave the issue number empty, and fill the `task_file` input with any markdown path. The repository variable `ANZERAI_TASK_FILE` sets the default path for manual runs and push runs. Without it, the default is `anzerai-task.md`.

Push runs need a human actor with an allowed repository role, a non-fork repository, the pinned workflow file, and the default branch. The run number labels the task.

If you set both inputs in a manual run, the task file wins.

When the task file is empty, the workflow exits without a Core job. This happens after you merge a result pull request and the emptied task file reaches the default branch.

## Result file

When verification passes, or when no verification command is set, `deliver-github --summary` writes the result file into the same pull request branch and empties the task file. The result file lists the task number, task file path, job ID, model, patch digest, changed files, and every verification attempt. The pull request title is `AnzerAI: task #N` for the workflow run number `N`. The pull request never merges.

After you merge the pull request, the task file is empty on the default branch. Write a new prompt in it to start another task.

If a job fails, verification fails after all repair rounds, or delivery stops, no result file is written and no pull request is opened. Read the workflow log for the error.

## Workflow steps for a task run

The example workflow adds these steps to the issue flow:

1. `task-read --file PATH --output task.txt` checks the markdown path and size, writes the prompt text to `task.txt`, and prints `task_file` and `result_file` as JSON.
2. `snapshot-write` skips the task file, the result file, and the local `task.txt` and `task.json` helper files that the workflow writes.
3. `submit-github --kind task --number RUN_NUMBER` admits the run. Core checks the workflow pin, the actor role, the default branch, and the run title `anzerai-v2:task:RUN_NUMBER`. No issue or pull request is fetched or needed.
4. `execute-github`, `wait-execution-github` and `verify-github` work as in the issue flow, with the same `task.txt`.
5. `deliver-github --summary RESULT_FILE --task-file TASK_FILE` commits the patch and the result markdown, empties the task file, then opens the pull request.

## Limits

- Task files are bounded to 1900 bytes because the repair route uses the same task text and a 1900 byte limit.
- One task file gives one task text. Long prompts in the markdown file count toward the limit.
- A push run needs a change to the configured `on.push.paths` path. Manual runs accept any valid markdown path.
- The workflow pin covers the whole workflow file. Change the path, the task file name, or the client commit only together with a new Core pin.
- Core trusts the task text and snapshot from the workflow, as it does for an issue body. Review every pull request before merging.

See [delivery](DELIVERY.md), [setup](SETUP.md), [security](SECURITY.md), and the [API contracts](API.md).
