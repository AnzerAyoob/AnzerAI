import argparse
import json
import sys
from pathlib import Path

from .api import (
    AnzerAIClient,
    ConfigurationError,
    DeliveryError,
    ExecutionError,
    VerificationError,
    build_task_note,
    execute_and_wait,
    execute_github,
    publish_delivery,
    submit_github,
    verify_and_repair,
    write_execution_result,
)
from .bridge import BridgeError
from .delivery import (
    DeliveryConflict,
    build_commit,
    build_task_note,
    create_branch,
    create_commit,
    create_pull_request,
    parse_result_document,
    prepare_patch,
    require_branch,
    require_commit,
    require_pull_request,
    select_result,
    task_note_file,
)
from .execution import ExecutionArtifactError
from .taskfile import TaskFileError, inspect_task_file, read_task_file
from .verify import parse_verification_report


def emit(value):
    print(json.dumps(value, indent=2, sort_keys=True))


def path_arg(value):
    return Path(value)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="anzerai", description="AnzerAI public client and local tooling"
    )
    parser.add_argument("--api-url", default="")
    parser.add_argument("--timeout", type=float, default=30.0)
    sub = parser.add_subparsers(dest="command", required=True)

    snapshot = sub.add_parser(
        "snapshot", help="build a repository snapshot from the current checkout"
    )
    snapshot.add_argument("--repository", required=True)
    snapshot.add_argument("--repository-id", required=True, type=int)
    snapshot.add_argument("--owner-id", required=True, type=int)
    snapshot.add_argument("--revision", required=True)
    snapshot.add_argument("--output", required=True, type=path_arg)

    snapshot_write = sub.add_parser(
        "snapshot-write",
        help="build a repository snapshot from a workspace and write JSON",
    )
    snapshot_write.add_argument("--repository", required=True)
    snapshot_write.add_argument("--repository-id", required=True, type=int)
    snapshot_write.add_argument("--owner-id", required=True, type=int)
    snapshot_write.add_argument("--revision", required=True)
    snapshot_write.add_argument("--source", type=path_arg, default=Path("."))
    snapshot_write.add_argument("--skip", action="append", default=[])
    snapshot_write.add_argument("--output", required=True, type=path_arg)

    task_read = sub.add_parser(
        "task-read", help="validate a markdown task file and copy its text"
    )
    task_read.add_argument("--file", required=True)
    task_read.add_argument("--output", required=True, type=path_arg)
    task_read.add_argument("--source", type=path_arg, default=Path("."))

    for name in ("submit", "submit-github"):
        submit = sub.add_parser(name, help="submit a GitHub target for admission")
        submit.add_argument("--repository", required=True)
        submit.add_argument(
            "--kind", required=True, choices=("issue", "pull_request", "task")
        )
        submit.add_argument("--number", required=True, type=int)

    enqueue = sub.add_parser("enqueue", help="request a lifecycle check job")
    enqueue.add_argument("receipt_id")

    job = sub.add_parser("job", help="read a lifecycle check job")
    job.add_argument("job_id")

    cancel = sub.add_parser("cancel", help="cancel a lifecycle check job")
    cancel.add_argument("job_id")

    execution = sub.add_parser("execution", help="request a repository patch job")
    execution.add_argument("receipt_id")
    execution.add_argument("--provider", required=True)
    execution.add_argument("--model", required=True)
    execution.add_argument("--max-output-tokens", required=True, type=int)
    execution.add_argument("--task", required=True)
    execution.add_argument("--context", required=True, type=path_arg)
    execution.add_argument("--delay-seconds", type=int)
    execution.add_argument("--provider-key-env", default="ANZERAI_PROVIDER_API_KEY")

    execution_github = sub.add_parser(
        "execute-github", help="request a patch job with a GitHub OIDC token"
    )
    execution_github.add_argument("receipt_id")
    execution_github.add_argument("--provider", required=True)
    execution_github.add_argument("--model", required=True)
    execution_github.add_argument("--max-output-tokens", required=True, type=int)
    execution_github.add_argument("--task", required=True)
    execution_github.add_argument("--context", required=True, type=path_arg)
    execution_github.add_argument("--delay-seconds", type=int)
    execution_github.add_argument("--provider-key-env", default="ANZERAI_PROVIDER_API_KEY")

    for name in ("execution-github", "cancel-execution-github"):
        item = sub.add_parser(name, help="read or cancel a GitHub patch job")
        item.add_argument("job_id")

    wait = sub.add_parser(
        "wait-execution-github", help="poll a patch job and print its result"
    )
    wait.add_argument("job_id")
    wait.add_argument("--timeout-seconds", type=int, default=900)
    wait.add_argument("--poll-seconds", type=float, default=3.0)

    verify = sub.add_parser(
        "verify-github",
        help="verify a patch in a temporary copy and request bounded repairs",
    )
    verify.add_argument("job_id")
    verify.add_argument("--result", required=True, type=path_arg)
    verify.add_argument("--snapshot", required=True, type=path_arg)
    verify.add_argument("--task-file", required=True, type=path_arg)
    verify.add_argument("--source", type=path_arg, default=Path("."))
    verify.add_argument("--verify-command", required=True)
    verify.add_argument("--max-rounds", type=int, default=2)
    verify.add_argument("--timeout-seconds", type=int, default=300)
    verify.add_argument("--poll-seconds", type=float, default=3.0)
    verify.add_argument("--output", required=True, type=path_arg)
    verify.add_argument("--report", required=True, type=path_arg)

    deliver = sub.add_parser(
        "deliver-github", help="open a pull request for a succeeded patch job"
    )
    deliver.add_argument("job_id")
    deliver.add_argument("--result", required=True, type=path_arg)
    deliver.add_argument("--verification", type=path_arg)
    deliver.add_argument("--summary", type=path_arg)
    deliver.add_argument("--task-file")
    deliver.add_argument("--source", type=path_arg, default=Path("."))

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            from .context import build_snapshot

            snapshot = build_snapshot(
                args.repository, args.repository_id, args.owner_id, args.revision
            )
            args.output.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
            return 0
        if args.command == "snapshot-write":
            from .context import build_snapshot, snapshot_from_workspace

            snapshot = build_snapshot(
                args.repository,
                args.repository_id,
                args.owner_id,
                args.revision,
                files=snapshot_from_workspace(Path.cwd(), skip=args.skip),
                source=args.source,
            )
            args.output.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
            return 0
        if args.command == "task-read":
            task_file = read_task_file(args.source, args.file)
            result_file = inspect_task_file(args.file)
            args.output.write_bytes(task_file.encode("utf-8"))
            emit({"task_file": result_file, "result_file": task_note_file(result_file)})
            return 0

        client = AnzerAIClient(args.api_url, timeout=args.timeout)
        auth = "" if args.command.endswith("-github") else None
        if args.command == "submit":
            emit(client.submit_target(args.repository, args.kind, args.number))
        elif args.command == "submit-github":
            emit(submit_github(client, args.repository, args.kind, args.number))
        elif args.command == "enqueue":
            emit(client.enqueue(args.receipt_id))
        elif args.command == "job":
            emit(client.job(args.job_id))
        elif args.command == "cancel":
            emit(client.cancel(args.job_id))
        elif args.command == "execution":
            key_name = args.provider_key_env if args.provider != "mock" else None
            emit(
                client.request_execution(
                    args.receipt_id,
                    args.provider,
                    args.model,
                    args.max_output_tokens,
                    args.task,
                    json.loads(args.context.read_text(encoding="utf-8")),
                    delay=args.delay_seconds,
                    provider_key_env=key_name,
                    auth=auth,
                )
            )
        elif args.command == "execute-github":
            emit(
                execute_github(
                    client,
                    args.receipt_id,
                    args.provider,
                    args.model,
                    args.max_output_tokens,
                    args.task,
                    json.loads(args.context.read_text(encoding="utf-8")),
                    delay=args.delay_seconds,
                    provider_key_env=args.provider_key_env,
                )
            )
        elif args.command == "execution-github":
            emit(client.read_execution(args.job_id))
        elif args.command == "cancel-execution-github":
            emit(client.cancel_execution(args.job_id))
        elif args.command == "wait-execution-github":
            result = execute_and_wait(
                client,
                args.job_id,
                timeout=args.timeout_seconds,
                poll=args.poll_seconds,
            )
            write_execution_result(args.job_id, result)
        elif args.command == "verify-github":
            final = verify_and_repair(
                client,
                args.job_id,
                json.loads(args.result.read_text(encoding="utf-8")),
                json.loads(args.snapshot.read_text(encoding="utf-8")),
                args.task_file.read_text(encoding="utf-8"),
                args.source,
                args.verify_command,
                max_rounds=args.max_rounds,
                timeout=args.timeout_seconds,
                poll=args.poll_seconds,
            )
            args.report.write_text(json.dumps(final.report, indent=2), encoding="utf-8")
            write_execution_result(final.job_id, final.document)
            emit({"job_id": final.job_id, "verification": final.report["status"]})
        elif args.command == "deliver-github":
            document = parse_result_document(
                json.loads(args.result.read_text(encoding="utf-8"))
            )
            report = (
                parse_verification_report(
                    json.loads(args.verification.read_text(encoding="utf-8"))
                )
                if args.verification
                else None
            )
            note = None
            if args.summary or args.task_file:
                if not args.summary or not args.task_file:
                    raise DeliveryError(
                        "summary and task file are required for a task-file delivery"
                    )
                note = build_task_note(
                    document,
                    json.loads(args.summary.read_text(encoding="utf-8")),
                    args.source,
                )
            emit(
                publish_delivery(
                    client,
                    args.job_id,
                    document,
                    args.source,
                    verification=report,
                    task_file=args.task_file,
                    task_note=note,
                )
            )
        return 0
    except (
        ConfigurationError,
        DeliveryError,
        ExecutionArtifactError,
        ExecutionError,
        TaskFileError,
        VerificationError,
        BridgeError,
    ) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
