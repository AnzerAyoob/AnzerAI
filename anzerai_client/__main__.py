import argparse
import json
import os
from pathlib import Path

from anzerai_client.api import Client, ClientError, wait_execution
from anzerai_client.delivery import deliver, read_result_document
from anzerai_client.github import get_workflow_token
from anzerai_client.snapshot import build_snapshot, read_snapshot, write_snapshot
from anzerai_client.taskfile import (
    read_task_markdown,
    result_path,
    write_task_copy,
)
from anzerai_client.verify import (
    read_task_file,
    verify_and_repair,
    write_document,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Submit a reference to AnzerAI or look up its receipt."
    )
    parser.add_argument(
        "--allow-loopback-http",
        action="store_true",
        help="Use a local development service.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("submit", "submit-github"):
        submit = commands.add_parser(command)
        submit.add_argument("--repository", required=True)
        submit.add_argument(
            "--kind", required=True, choices=("issue", "pull_request", "task")
        )
        submit.add_argument("--number", required=True, type=int)
        if command == "submit":
            submit.add_argument("--idempotency-key", required=True)
    enqueue = commands.add_parser("enqueue-github")
    enqueue.add_argument("receipt_id")
    enqueue.add_argument("--delay-seconds", type=int, default=0)
    for name in ("infer-github", "analyze-github", "execute-github"):
        infer = commands.add_parser(name)
        infer.add_argument("receipt_id")
        infer.add_argument(
            "--provider", required=True, choices=("gemini", "openrouter", "mock")
        )
        infer.add_argument("--model", required=True)
        infer.add_argument(
            "--max-output-tokens",
            type=int,
            default=1024 if name == "analyze-github" else 32,
        )
        infer.add_argument("--timeout", type=int, default=10)
        infer.add_argument("--temperature", type=float)
        if name in ("analyze-github", "execute-github"):
            infer.add_argument("--task", required=True)
            infer.add_argument("--context", required=True)
    for command in (
        "status",
        "status-github",
        "job-github",
        "cancel-github",
        "inference-github",
        "cancel-inference-github",
        "analysis-github",
        "cancel-analysis-github",
        "execution-github",
        "cancel-execution-github",
    ):
        status = commands.add_parser(command)
        status.add_argument("job_id")
    snapshot = commands.add_parser("snapshot-write")
    snapshot.add_argument("--repository", required=True)
    snapshot.add_argument("--repository-id", required=True, type=int)
    snapshot.add_argument("--owner-id", required=True, type=int)
    snapshot.add_argument("--revision", required=True)
    snapshot.add_argument("--output", required=True)
    snapshot.add_argument("--skip", action="append", default=[])
    waiting = commands.add_parser("wait-execution-github")
    task_read = commands.add_parser("task-read")
    task_read.add_argument("--file", required=True)
    task_read.add_argument("--output", required=True)
    waiting.add_argument("job_id")
    waiting.add_argument("--timeout-seconds", type=int, default=900)
    waiting.add_argument("--poll-seconds", type=float, default=3)
    delivery = commands.add_parser("deliver-github")
    delivery.add_argument("job_id")
    delivery.add_argument("--result", required=True)
    delivery.add_argument("--verification")
    delivery.add_argument("--summary")
    delivery.add_argument("--task-file")
    verification = commands.add_parser("verify-github")
    verification.add_argument("job_id")
    verification.add_argument("--result", required=True)
    verification.add_argument("--snapshot", required=True)
    verification.add_argument("--task-file", required=True)
    verification.add_argument("--source", default=".")
    verification.add_argument("--verify-command", required=True)
    verification.add_argument("--max-rounds", type=int, default=2)
    verification.add_argument("--timeout-seconds", type=float, default=300)
    verification.add_argument("--repair-timeout-seconds", type=float, default=900)
    verification.add_argument("--poll-seconds", type=float, default=3)
    verification.add_argument("--output", required=True)
    verification.add_argument("--report", required=True)
    args = parser.parse_args()
    if args.command == "snapshot-write":
        try:
            document = build_snapshot(
                Path.cwd(),
                args.repository,
                args.repository_id,
                args.owner_id,
                args.revision,
                skip=(args.output, *args.skip),
            )
            totals = sum(item["size"] for item in document["files"])
            write_snapshot(args.output, document)
        except (ClientError, OSError) as error:
            parser.exit(1, f"anzerai: {error}\n")
        print(json.dumps({"files": len(document["files"]), "bytes": totals}))
        return 0
    if args.command == "task-read":
        try:
            task_file, prompt = read_task_markdown(args.file)
            target = result_path(task_file)
            write_task_copy(args.output, prompt)
        except ClientError as error:
            parser.exit(1, f"anzerai: {error}\n")
        print(
            json.dumps(
                {
                    "task_file": task_file,
                    "result_file": target,
                    "bytes": len(prompt.encode("utf-8")),
                }
            )
        )
        return 0
    if args.command == "deliver-github":
        try:
            document = read_result_document(args.result)
            report = (
                read_result_document(args.verification) if args.verification else None
            )
            outcome = deliver(
                document,
                args.job_id,
                os.environ.get("GITHUB_TOKEN", ""),
                repository=os.environ.get("GITHUB_REPOSITORY", ""),
                verification=report,
                result_file=args.summary,
                task_file=args.task_file or "",
            )
        except ClientError as error:
            parser.exit(1, f"anzerai: {error}\n")
        print(json.dumps(outcome))
        return 0
    if args.command == "verify-github":
        try:
            document = read_result_document(args.result)
            snapshot = read_snapshot(args.snapshot)
            task = read_task_file(args.task_file)
            client = Client(
                os.environ.get("ANZERAI_API_URL", ""),
                get_workflow_token(os.environ),
                allow_loopback_http=args.allow_loopback_http,
                github=True,
                api_key=os.environ.get("ANZERAI_API_KEY", ""),
            )
            provider_key = os.environ.get("ANZERAI_PROVIDER_API_KEY", "")
            final_document, report = verify_and_repair(
                document,
                args.job_id,
                repository=os.environ.get("GITHUB_REPOSITORY", ""),
                source=Path(args.source),
                command=args.verify_command,
                task=task,
                snapshot=snapshot,
                client=client,
                provider_key=provider_key,
                max_rounds=args.max_rounds,
                timeout_seconds=args.timeout_seconds,
                repair_timeout_seconds=args.repair_timeout_seconds,
                poll_seconds=args.poll_seconds,
                secrets=(
                    provider_key,
                    client.api_key,
                    os.environ.get("GITHUB_TOKEN", ""),
                ),
            )
            write_document(args.output, final_document)
            write_document(args.report, report)
        except ClientError as error:
            parser.exit(1, f"anzerai: {error}\n")
        print(json.dumps(report))
        return 0 if report["status"] == "passed" else 1
    try:
        github = args.command.endswith("-github")
        token = (
            get_workflow_token(os.environ)
            if github
            else os.environ.get("ANZERAI_API_KEY", "")
        )
        client = Client(
            os.environ.get("ANZERAI_API_URL", ""),
            token,
            allow_loopback_http=args.allow_loopback_http,
            github=github,
            api_key=os.environ.get("ANZERAI_API_KEY", "") if github else "",
        )
        if args.command.startswith("submit"):
            job = client.submit(
                args.repository,
                args.kind,
                args.number,
                getattr(args, "idempotency_key", None),
            )
        elif args.command == "enqueue-github":
            job = client.enqueue(args.receipt_id, args.delay_seconds)
        elif args.command in ("infer-github", "analyze-github", "execute-github"):
            generation = {
                "provider": args.provider,
                "model": args.model,
                "max_output_tokens": args.max_output_tokens,
                "timeout": args.timeout,
                "temperature": args.temperature,
            }
            key = os.environ.get("ANZERAI_PROVIDER_API_KEY", "")
            if args.command == "analyze-github":
                job = client.enqueue_analysis(
                    args.receipt_id,
                    generation,
                    key,
                    task=args.task,
                    context=read_snapshot(args.context),
                )
            elif args.command == "execute-github":
                job = client.enqueue_execution(
                    args.receipt_id,
                    generation,
                    key,
                    task=args.task,
                    context=read_snapshot(args.context),
                )
            else:
                job = client.enqueue_inference(args.receipt_id, generation, key)
        elif args.command in ("analysis-github", "cancel-analysis-github"):
            job = client.analysis(
                args.job_id, cancel=args.command == "cancel-analysis-github"
            )
        elif args.command in ("execution-github", "cancel-execution-github"):
            job = client.execution(
                args.job_id, cancel=args.command == "cancel-execution-github"
            )
        elif args.command in ("inference-github", "cancel-inference-github"):
            job = client.inference(
                args.job_id, cancel=args.command == "cancel-inference-github"
            )
        elif args.command == "wait-execution-github":
            job = wait_execution(
                client, args.job_id, args.timeout_seconds, args.poll_seconds
            )
        elif args.command == "job-github":
            job = client.job(args.job_id)
        elif args.command == "cancel-github":
            job = client.cancel(args.job_id)
        else:
            job = client.status(args.job_id)
    except ClientError as error:
        parser.exit(1, f"anzerai: {error}\n")
    print(json.dumps(job))
    if args.command == "wait-execution-github" and job["job"]["status"] != "succeeded":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
