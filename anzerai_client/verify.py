"""Apply a patch to a temporary copy, run a verification command and request bounded repairs."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from time import monotonic

from anzerai_client.api import ClientError, wait_execution
from anzerai_client.delivery import apply_hunks, validate_artifact
from anzerai_client.snapshot import PRIVATE_COMPONENTS, SECRET_TEXT

DOCUMENT_FIELDS = {"job", "provider", "model", "result", "requests"}

MAX_COMMAND = 2048
MAX_REPAIRS = 4
MAX_TIMEOUT = 1200
MAX_OUTPUT = 65536
MAX_FAILURE = 4000
MAX_TASK = 8192
MAX_REPORT_BYTES = 65536
MAX_SOURCE_FILES = 100000
MAX_SOURCE_BYTES = 1073741824
SKIP_DIRS = {".git", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".tox"}
SAFE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP", "USER")


def mask_output(text: str, secrets=()) -> str:
    masked = SECRET_TEXT.sub("[redacted]", text)
    for value in secrets:
        if isinstance(value, str) and len(value) >= 8:
            masked = masked.replace(value, "[redacted]")
    return masked


def bounded_failure(output: str, secrets=()) -> str:
    masked = mask_output(output, secrets).strip()
    encoded = masked.encode("utf-8", errors="ignore")
    if len(encoded) > MAX_FAILURE:
        encoded = encoded[-MAX_FAILURE:]
        masked = encoded.decode("utf-8", errors="ignore").strip()
    return masked or "verification command failed without output"


def command_environment(source_env) -> dict:
    env = {"CI": "true", "PYTHONDONTWRITEBYTECODE": "1"}
    for name in SAFE_ENV:
        if name in source_env:
            env[name] = source_env[name]
    return env


def copy_source(source: Path, destination: Path) -> None:
    source = Path(source)
    if not source.is_dir() or source.is_symlink():
        raise ClientError("verification source directory is missing")
    files = total = 0
    for directory, subdirectories, names in os.walk(source, followlinks=False):
        current = Path(directory)
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if name not in SKIP_DIRS and not (current / name).is_symlink()
        )
        target_dir = destination / current.relative_to(source)
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in sorted(names):
            path = current / name
            if path.is_symlink() or not path.is_file():
                continue
            files += 1
            total += path.stat().st_size
            if files > MAX_SOURCE_FILES or total > MAX_SOURCE_BYTES:
                raise ClientError("verification source is too large")
            try:
                shutil.copy2(path, target_dir / name)
            except OSError:
                raise ClientError("could not copy the verification source") from None


def prepare_copy(
    document: dict, job_id: str, repository: str, source: Path, destination: Path
) -> dict:
    artifact = validate_artifact(document, job_id, repository)
    copy_source(source, destination)
    for path, entry in sorted(artifact["files"].items()):
        target = destination.joinpath(*path.split("/"))
        if target.is_symlink() or not target.is_file():
            raise ClientError("verification baseline file is missing")
        try:
            raw = target.read_bytes()
            baseline = raw.decode("utf-8")
        except (OSError, UnicodeError):
            raise ClientError("verification baseline file is not available") from None
        if (
            len(raw) != entry["before"]["bytes"]
            or hashlib.sha256(raw).hexdigest() != entry["before"]["sha256"]
        ):
            raise ClientError("verification baseline does not match the patch result")
        updated = apply_hunks(baseline, artifact["hunks"][path])
        encoded = updated.encode("utf-8")
        if (
            len(encoded) != entry["after"]["bytes"]
            or hashlib.sha256(encoded).hexdigest() != entry["after"]["sha256"]
        ):
            raise ClientError("patch result does not match its recorded hashes")
        try:
            target.write_bytes(encoded)
        except OSError:
            raise ClientError("could not write the verification copy") from None
    return artifact


def run_verification(command: str, cwd: Path, timeout: float) -> dict:
    started = monotonic()

    def outcome(output: bytes, exit_code, timed_out: bool) -> dict:
        return {
            "passed": exit_code == 0 and not timed_out,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "duration_seconds": round(monotonic() - started, 3),
            "output": output.decode("utf-8", errors="replace")[-MAX_OUTPUT:],
        }

    try:
        completed = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", command],
            cwd=str(cwd),
            env=command_environment(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raw = error.output or b""
        if isinstance(raw, str):
            raw = raw.encode("utf-8", errors="replace")
        return outcome(raw, None, True)
    except OSError:
        raise ClientError("could not start the verification command") from None
    return outcome(completed.stdout, completed.returncode, False)


def verify_and_repair(
    document: dict,
    job_id: str,
    *,
    repository: str,
    source: Path,
    command: str,
    task: str,
    snapshot: dict,
    client,
    provider_key: str,
    max_rounds: int = 2,
    timeout_seconds: float = 300,
    repair_timeout_seconds: float = 900,
    poll_seconds: float = 3,
    workspace_parent=None,
    wait=None,
    secrets=(),
) -> tuple[dict, dict]:
    """Verify one patch, request bounded repairs, and return the final result and report."""
    if (
        not isinstance(command, str)
        or not 1 <= len(command) <= MAX_COMMAND
        or "\x00" in command
    ):
        raise ClientError("verification command is required")
    if type(max_rounds) is not int or not 0 <= max_rounds <= MAX_REPAIRS:
        raise ClientError("invalid repair round limit")
    if (
        type(timeout_seconds) not in (int, float)
        or not 1 <= timeout_seconds <= MAX_TIMEOUT
    ):
        raise ClientError("invalid verification timeout")
    if (
        type(repair_timeout_seconds) not in (int, float)
        or not 1 <= repair_timeout_seconds <= 3600
    ):
        raise ClientError("invalid repair timeout")
    if not isinstance(task, str) or not task.strip() or len(task) > MAX_TASK:
        raise ClientError("verification task text is required")
    if (
        not isinstance(snapshot, dict)
        or not isinstance(repository, str)
        or not repository
    ):
        raise ClientError("verification inputs are invalid")
    if not isinstance(provider_key, str):
        raise ClientError("verification inputs are invalid")
    if wait is None:

        def wait(target):
            return wait_execution(client, target, repair_timeout_seconds, poll_seconds)

    current_document, current_job = document, job_id
    attempts = []
    rounds = 0
    status = "failed"
    for round_number in range(max_rounds + 1):
        if (
            not isinstance(current_document, dict)
            or current_document.keys() != DOCUMENT_FIELDS
            or not isinstance(current_document["provider"], str)
            or not isinstance(current_document["model"], str)
            or not isinstance(current_document["requests"], list)
        ):
            raise ClientError("invalid patch result document")
        workspace = Path(
            tempfile.mkdtemp(
                prefix="anzerai-verify-",
                dir=str(workspace_parent) if workspace_parent else None,
            )
        )
        try:
            artifact = prepare_copy(
                current_document, current_job, repository, source, workspace / "repo"
            )
            run = run_verification(command, workspace / "repo", timeout_seconds)
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
        attempts.append(
            {
                "round": round_number,
                "job_id": current_job,
                "passed": run["passed"],
                "exit_code": run["exit_code"],
                "timed_out": run["timed_out"],
                "duration_seconds": run["duration_seconds"],
            }
        )
        if run["passed"]:
            status = "passed"
            break
        if round_number == max_rounds:
            status = "failed"
            break
        repair_job = client.enqueue_repair(
            current_document["job"]["receipt_id"],
            current_document["provider"],
            provider_key,
            task=task,
            context=snapshot,
            source_job_id=current_job,
            failure=bounded_failure(run["output"], secrets),
            previous_patch=artifact["patch"],
        )
        rounds += 1
        result = wait(repair_job["id"])
        current_document, current_job = result, repair_job["id"]
        if result["job"]["status"] != "succeeded":
            status = "repair_failed"
            break
    report = {
        "version": 1,
        "status": status,
        "job_id": current_job,
        "rounds": rounds,
        "command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest(),
        "attempts": attempts,
    }
    return current_document, report


def _workspace_source(name: str) -> Path:
    try:
        raw_path = Path(name)
        if (
            not raw_path.parts
            or raw_path.anchor
            or ".." in raw_path.parts
            or raw_path.suffix.lower() != ".json"
            or any(
                part.lower() in PRIVATE_COMPONENTS or part.lower().startswith(".env")
                for part in raw_path.parts
            )
            or any(
                word in raw_path.name.lower()
                for word in ("credential", "secret", "keyring", "service-account")
            )
        ):
            raise ValueError
        root = Path.cwd().resolve()
        file = root
        for part in raw_path.parts:
            file /= part
            if file.is_symlink() or file.is_junction():
                raise ValueError
        resolved = file.resolve()
        if not resolved.is_relative_to(root) or resolved == root:
            raise ValueError
        return resolved
    except (OSError, ValueError):
        raise ClientError(
            "invalid verification output path within the current workspace"
        ) from None


def write_document(name: str, document: dict) -> None:
    resolved = _workspace_source(name)
    try:
        data = json.dumps(document, ensure_ascii=True, separators=(",", ":"))
        if len(data.encode("utf-8")) > MAX_REPORT_BYTES:
            raise ValueError
        resolved.write_text(data, encoding="utf-8")
    except (OSError, ValueError, TypeError, RecursionError):
        raise ClientError("could not write the verification output") from None


def read_task_file(name: str) -> str:
    try:
        raw_path = Path(name)
        if (
            not raw_path.parts
            or raw_path.anchor
            or ".." in raw_path.parts
            or raw_path.suffix.lower() != ".txt"
            or any(
                part.lower() in PRIVATE_COMPONENTS or part.lower().startswith(".env")
                for part in raw_path.parts
            )
            or any(
                word in raw_path.name.lower()
                for word in ("credential", "secret", "keyring", "service-account")
            )
        ):
            raise ValueError
        root = Path.cwd().resolve()
        file = root
        for part in raw_path.parts:
            file /= part
            if file.is_symlink() or file.is_junction():
                raise ValueError
        resolved = file.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            raise ValueError
        data = resolved.read_bytes()
        if not 1 <= len(data) <= MAX_TASK:
            raise ValueError
        task = data.decode("utf-8").strip()
        if not task or "\x00" in task:
            raise ValueError
        return task
    except (OSError, ValueError):
        raise ClientError("invalid task file within the current workspace") from None
