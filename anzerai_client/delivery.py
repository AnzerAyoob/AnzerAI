"""Create a branch and pull request from a validated AnzerAI patch result."""

import base64
import hashlib
import json
import re
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from anzerai_client.api import JOB_ID, Client, ClientError, NoRedirect
from anzerai_client.snapshot import PRIVATE_COMPONENTS
from anzerai_client.taskfile import task_path

API_ORIGIN = "https://api.github.com"
GITHUB_TOKEN = re.compile(r"[A-Za-z0-9_]{20,512}")
COMMIT = re.compile(r"[a-f0-9]{40}")
SHA256 = re.compile(r"[a-f0-9]{64}")
SEGMENT = re.compile(r"[A-Za-z0-9_.@+ -]{1,100}")
NAME = re.compile(r"[A-Za-z0-9._/-]{1,200}")
LABEL = re.compile(r"[A-Za-z0-9._/-]{1,100}")
HUNK = re.compile(r"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")
MAX_API_RESPONSE = 1048576
MAX_RESULT_FILE = 262144
MAX_BASELINE_BYTES = 1048576


def safe_path(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 240:
        raise ClientError("invalid path in patch result")
    parts = value.split("/")
    if any(
        not SEGMENT.fullmatch(part)
        or part in {".", ".."}
        or part.strip() != part
        or part.endswith(".")
        for part in parts
    ):
        raise ClientError("invalid path in patch result")
    if parts[0].lower() == ".github" or parts[0].lower() in PRIVATE_COMPONENTS:
        raise ClientError("patch result targets a protected path")
    return value


def parse_patch(patch: object) -> dict[str, list[dict]]:
    if not isinstance(patch, str) or not patch or len(patch.encode("utf-8")) > 262144:
        raise ClientError("invalid patch result")
    lines = patch.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    entries: dict[str, list[dict]] = {}
    index = 0
    while index < len(lines):
        if (
            index + 1 >= len(lines)
            or not lines[index].startswith("--- a/")
            or not lines[index + 1].startswith("+++ b/")
        ):
            raise ClientError("invalid patch result")
        path = lines[index][6:]
        if path != lines[index + 1][6:]:
            raise ClientError("invalid patch result")
        path = safe_path(path)
        if path in entries:
            raise ClientError("invalid patch result")
        index += 2
        hunks = []
        while index < len(lines) and lines[index].startswith("@@ "):
            match = HUNK.fullmatch(lines[index])
            if match is None:
                raise ClientError("invalid patch result")
            old_start = int(match[1])
            old_count = int(match[2]) if match[2] is not None else 1
            new_start = int(match[3])
            new_count = int(match[4]) if match[4] is not None else 1
            index += 1
            old_lines: list[str] = []
            new_lines: list[str] = []
            remaining_old, remaining_new = old_count, new_count
            while remaining_old or remaining_new:
                if index >= len(lines):
                    raise ClientError("invalid patch result")
                line = lines[index]
                index += 1
                if not line or line[0] not in " -+":
                    raise ClientError("invalid patch result")
                tag, text = line[0], line[1:]
                if tag in " -":
                    remaining_old -= 1
                    old_lines.append(text)
                if tag in " +":
                    remaining_new -= 1
                    new_lines.append(text)
                if remaining_old < 0 or remaining_new < 0:
                    raise ClientError("invalid patch result")
            hunks.append(
                {
                    "old_start": old_start,
                    "old_count": old_count,
                    "new_start": new_start,
                    "new_count": new_count,
                    "old": old_lines,
                    "new": new_lines,
                }
            )
        if not hunks or (index < len(lines) and not lines[index].startswith("--- a/")):
            raise ClientError("invalid patch result")
        entries[path] = hunks
    if not entries:
        raise ClientError("invalid patch result")
    return entries


def apply_hunks(original: str, hunks: list[dict]) -> str:
    if original and not original.endswith("\n"):
        raise ClientError("repository file format is not supported")
    lines = original.splitlines(keepends=True)
    result: list[str] = []
    cursor = 0
    for hunk in hunks:
        count = hunk["old_count"]
        position = hunk["old_start"] - 1 if count else hunk["old_start"]
        if position < cursor or position > len(lines) or position + count > len(lines):
            raise ClientError("patch does not match the repository file")
        if lines[position : position + count] != [line + "\n" for line in hunk["old"]]:
            raise ClientError("patch does not match the repository file")
        result.extend(lines[cursor:position])
        result.extend(line + "\n" for line in hunk["new"])
        cursor = position + count
    result.extend(lines[cursor:])
    return "".join(result)


def read_result_document(name: str) -> dict:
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
        resolved = file.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise ValueError
        if resolved.stat().st_size > MAX_RESULT_FILE:
            raise ValueError
        data = resolved.read_bytes()
        if len(data) > MAX_RESULT_FILE:
            raise ValueError
        document = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ClientError(
            "invalid result document within the current workspace"
        ) from None
    if not isinstance(document, dict):
        raise ClientError("invalid result document within the current workspace")
    return document


def validate_artifact(document: dict, job_id: str, repository: str) -> dict:
    job = document.get("job")
    try:
        Client._validate_lifecycle(job, "repository_patch")
    except (ClientError, TypeError, KeyError):
        raise ClientError("invalid patch result document") from None
    if (
        job["id"] != job_id
        or job["kind"] not in ("issue", "task")
        or job["status"] != "succeeded"
        or job["repository"] != repository
    ):
        raise ClientError("patch result does not match this job or repository")
    artifact = document.get("result")
    if (
        not isinstance(artifact, dict)
        or artifact.get("version") != 1
        or artifact.get("status") != "patch_applied"
    ):
        raise ClientError("patch result is missing an applied artifact")
    binding = artifact.get("binding")
    patch = artifact.get("patch")
    digest = artifact.get("patch_digest")
    approved = artifact.get("approved_paths")
    changed = artifact.get("changed_files")
    model = artifact.get("model")
    if (
        not isinstance(binding, dict)
        or not isinstance(binding.get("revision"), str)
        or not COMMIT.fullmatch(binding["revision"])
        or not isinstance(patch, str)
        or not isinstance(digest, str)
        or not SHA256.fullmatch(digest)
        or digest != hashlib.sha256(patch.encode("utf-8")).hexdigest()
        or not isinstance(approved, list)
        or any(not isinstance(item, str) for item in approved)
        or not isinstance(changed, list)
        or not 1 <= len(changed) <= 20
        or not isinstance(model, dict)
        or not isinstance(model.get("provider"), str)
        or not LABEL.fullmatch(model["provider"])
        or not isinstance(model.get("model"), str)
        or not LABEL.fullmatch(model["model"])
    ):
        raise ClientError("invalid patch result artifact")
    files = {}
    for entry in changed:
        if (
            not isinstance(entry, dict)
            or entry.keys() != {"path", "before", "after"}
            or not isinstance(entry["before"], dict)
            or entry["before"].keys() != {"sha256", "bytes"}
            or not isinstance(entry["after"], dict)
            or entry["after"].keys() != {"sha256", "bytes"}
        ):
            raise ClientError("invalid patch result artifact")
        path = safe_path(entry["path"])
        if path in files or path not in approved:
            raise ClientError("patch result modifies an unapproved path")
        for side in ("before", "after"):
            value = entry[side]
            if (
                not isinstance(value["sha256"], str)
                or not SHA256.fullmatch(value["sha256"])
                or type(value["bytes"]) is not int
                or not 0 <= value["bytes"] <= MAX_BASELINE_BYTES
            ):
                raise ClientError("invalid patch result artifact")
        files[path] = entry
    hunks = parse_patch(patch)
    if set(hunks) != set(files):
        raise ClientError("patch result files do not match the patch")
    repair = artifact.get("repair")
    if repair is not None and (
        not isinstance(repair, dict)
        or repair.keys() != {"round", "source_job_id", "failure_digest"}
        or type(repair["round"]) is not int
        or not 1 <= repair["round"] <= 10
        or not isinstance(repair["source_job_id"], str)
        or not JOB_ID.fullmatch(repair["source_job_id"])
        or not isinstance(repair["failure_digest"], str)
        or not SHA256.fullmatch(repair["failure_digest"])
    ):
        raise ClientError("invalid patch result artifact")
    return {
        "revision": binding["revision"],
        "files": files,
        "hunks": hunks,
        "provider": model["provider"],
        "model": model["model"],
        "digest": digest,
        "kind": job["kind"],
        "number": job["number"],
        "repair": repair,
        "patch": patch,
    }


class GitHubAPI:
    def __init__(self, token: str, opener=None):
        if not isinstance(token, str) or not GITHUB_TOKEN.fullmatch(token):
            raise ClientError("GITHUB_TOKEN is required for delivery")
        self.token = token
        self.opener = opener or build_opener(NoRedirect(), ProxyHandler({}))

    def call(self, method: str, path: str, body: dict | None = None, *, missing=False):
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        request = Request(API_ORIGIN + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                if response.headers.get_content_type() != "application/json":
                    raise ClientError("GitHub returned an invalid response")
                raw = response.read(MAX_API_RESPONSE + 1)
        except HTTPError as error:
            code = error.code
            error.close()
            if missing and code == 404:
                return None
            raise ClientError(
                f"GitHub rejected the delivery request (HTTP {code})"
            ) from None
        except (URLError, OSError, HTTPException, UnicodeError):
            raise ClientError("could not reach the GitHub API") from None
        if len(raw) > MAX_API_RESPONSE or self.token.encode("ascii") in raw:
            raise ClientError("GitHub returned an invalid response")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise ClientError("GitHub returned invalid JSON") from None


def validate_verification(report: object, job_id: str) -> dict:
    """Check the workflow verification report written by verify-github."""
    fields = {
        "version",
        "status",
        "job_id",
        "rounds",
        "command_sha256",
        "attempts",
    }
    if (
        not isinstance(report, dict)
        or report.keys() != fields
        or type(report["version"]) is not int
        or report["version"] != 1
        or report["status"] != "passed"
        or report["job_id"] != job_id
        or type(report["rounds"]) is not int
        or not 0 <= report["rounds"] <= 10
        or not isinstance(report["command_sha256"], str)
        or not SHA256.fullmatch(report["command_sha256"])
        or not isinstance(report["attempts"], list)
        or not 1 <= len(report["attempts"]) <= 12
    ):
        raise ClientError("invalid verification report")
    for attempt in report["attempts"]:
        if (
            not isinstance(attempt, dict)
            or attempt.keys()
            != {
                "round",
                "job_id",
                "passed",
                "exit_code",
                "timed_out",
                "duration_seconds",
            }
            or type(attempt["round"]) is not int
            or not 0 <= attempt["round"] <= 10
            or not isinstance(attempt["job_id"], str)
            or not JOB_ID.fullmatch(attempt["job_id"])
            or type(attempt["passed"]) is not bool
            or not (attempt["exit_code"] is None or type(attempt["exit_code"]) is int)
            or type(attempt["timed_out"]) is not bool
            or type(attempt["duration_seconds"]) not in (int, float)
        ):
            raise ClientError("invalid verification report")
    last = report["attempts"][-1]
    if last["job_id"] != job_id or last["passed"] is not True:
        raise ClientError("invalid verification report")
    return report


def pull_body(artifact: dict) -> str:
    changed = sorted(artifact["files"])
    kind = artifact["kind"]
    if kind == "task":
        lines = [f"Generated by AnzerAI for task #{artifact['number']}.", ""]
        if artifact.get("task_file"):
            lines.append(
                "- Task file (emptied in this pull request): `"
                + artifact["task_file"]
                + "`"
            )
    else:
        lines = [f"Generated by AnzerAI from issue #{artifact['number']}.", ""]
    lines.extend(
        [
            "- Job: " + artifact["job_id"],
            f"- Model: {artifact['model']} ({artifact['provider']})",
            f"- Patch digest: {artifact['digest']}",
        ]
    )
    if artifact.get("result_file"):
        lines.append("- Result notes: `" + artifact["result_file"] + "`")
    if artifact.get("repair") is not None:
        lines.append(
            "- Repair round: "
            + str(artifact["repair"]["round"])
            + " (replacement patch after a failed verification)"
        )
    lines.append("- Files changed:")
    lines.extend("  - `" + path + "`" for path in changed)
    verification = artifact.get("verification")
    if verification is not None:
        lines.extend(
            [
                "",
                "The patch passed AnzerAI validation and the workflow verification "
                f"command after {verification['rounds']} repair round(s). Review the "
                "change before merging.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "The patch passed AnzerAI validation against the checked-out snapshot, "
                "but it was not tested. Review and test before merging.",
            ]
        )
    lines.append("")
    if kind == "issue":
        lines.append(f"Fixes #{artifact['number']}")
        lines.append("")
    return "\n".join(lines)


def result_markdown(artifact: dict, task_file: str = "") -> str:
    """Build the markdown notes committed next to a task-file patch."""
    kind = artifact["kind"]
    lines = ["# AnzerAI result", ""]
    if kind == "task":
        lines.append(f"- Task: #{artifact['number']}")
        if task_file:
            lines.append(f"- Task file: `{task_file}`")
    else:
        lines.append(f"- Issue: #{artifact['number']}")
    lines.extend(
        [
            f"- Job: {artifact['job_id']}",
            f"- Model: {artifact['model']} ({artifact['provider']})",
            f"- Patch digest: {artifact['digest']}",
            "- Files changed:",
        ]
    )
    lines.extend("  - `" + path + "`" for path in sorted(artifact["files"]))
    lines.append("")
    verification = artifact.get("verification")
    if verification is not None:
        lines.append(
            "The verification command passed after "
            f"{verification['rounds']} repair round(s)."
        )
        lines.extend(
            [
                "",
                "| Round | Job | Result | Exit code | Seconds |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for attempt in verification["attempts"]:
            outcome = (
                "passed"
                if attempt["passed"]
                else "timed out"
                if attempt["timed_out"]
                else "failed"
            )
            exit_code = (
                "-" if attempt["exit_code"] is None else str(attempt["exit_code"])
            )
            lines.append(
                f"| {attempt['round']} | {attempt['job_id']} | {outcome} "
                f"| {exit_code} | {attempt['duration_seconds']} |"
            )
    else:
        lines.append(
            "The patch passed AnzerAI validation against the checked-out snapshot, "
            "but the verification command was not run."
        )
    lines.extend(["", "Review this change before merging.", ""])
    return "\n".join(lines)


def deliver(
    document: dict,
    job_id: str,
    token: str,
    *,
    repository: str,
    opener=None,
    verification: dict | None = None,
    result_file: str | None = None,
    task_file: str = "",
) -> dict:
    if not isinstance(repository, str) or not repository or repository.count("/") != 1:
        raise ClientError("GITHUB_REPOSITORY is required for delivery")
    repository = repository.lower()
    if document.keys() != {"job", "provider", "model", "result", "requests"}:
        raise ClientError("invalid patch result document")
    artifact = validate_artifact(document, job_id, repository)
    if verification is not None:
        verification = validate_verification(verification, job_id)
        if verification["rounds"] != (artifact["repair"] or {}).get("round", 0):
            raise ClientError("verification report does not match the patch result")
    task_file = task_path(task_file) if task_file else ""
    if task_file and task_file in artifact["files"]:
        raise ClientError("task file conflicts with the patch result")
    notes = None
    if result_file is not None:
        result_file = task_path(result_file)
        if result_file in artifact["files"] or result_file == task_file:
            raise ClientError("result file conflicts with the patch result")
        notes = result_markdown(
            artifact | {"job_id": job_id, "verification": verification}, task_file
        )
        if len(notes.encode("utf-8")) > MAX_RESULT_FILE:
            raise ClientError("result file is too large")
    api = GitHubAPI(token, opener)
    root = f"/repos/{repository}"
    info = api.call("GET", root)
    if (
        not isinstance(info, dict)
        or not isinstance(info.get("full_name"), str)
        or info["full_name"].lower() != repository
        or not isinstance(info.get("default_branch"), str)
        or not NAME.fullmatch(info["default_branch"])
        or ".." in info["default_branch"]
    ):
        raise ClientError("GitHub repository metadata is not valid")
    base = info["default_branch"]
    revision = artifact["revision"]
    kind = artifact["kind"]
    branch = f"anzerai/{kind}-{artifact['number']}-{job_id[:8]}"
    if api.call("GET", f"{root}/git/ref/heads/{branch}", missing=True) is not None:
        raise ClientError("delivery branch already exists")
    updates = {}
    for path, entry in sorted(artifact["files"].items()):
        contents = api.call(
            "GET",
            f"{root}/contents/{quote(path, safe='/')}?ref={revision}",
        )
        if (
            not isinstance(contents, dict)
            or contents.get("type") != "file"
            or contents.get("encoding") != "base64"
            or not isinstance(contents.get("content"), str)
            or len(contents["content"]) > 2 * MAX_BASELINE_BYTES
        ):
            raise ClientError("repository file is not available for delivery")
        try:
            compact = contents["content"].replace("\n", "").replace("\r", "")
            raw = base64.b64decode(compact, validate=True)
            baseline = raw.decode("utf-8")
        except (ValueError, UnicodeError):
            raise ClientError("repository file is not available for delivery") from None
        if (
            len(raw) != entry["before"]["bytes"]
            or hashlib.sha256(raw).hexdigest() != entry["before"]["sha256"]
        ):
            raise ClientError(
                "repository content at the base revision does not match the snapshot"
            )
        updated = apply_hunks(baseline, artifact["hunks"][path])
        encoded = updated.encode("utf-8")
        if (
            len(encoded) != entry["after"]["bytes"]
            or hashlib.sha256(encoded).hexdigest() != entry["after"]["sha256"]
        ):
            raise ClientError("patch result does not match its recorded hashes")
        updates[path] = encoded

    def tree_entry(path: str, encoded: bytes) -> dict:
        blob = api.call(
            "POST",
            f"{root}/git/blobs",
            {
                "content": base64.b64encode(encoded).decode("ascii"),
                "encoding": "base64",
            },
        )
        if (
            not isinstance(blob, dict)
            or not isinstance(blob.get("sha"), str)
            or not COMMIT.fullmatch(blob["sha"])
        ):
            raise ClientError("GitHub returned an invalid blob")
        return {"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]}

    tree_entries = [tree_entry(path, encoded) for path, encoded in updates.items()]
    if notes is not None:
        tree_entries.append(tree_entry(result_file, notes.encode("utf-8")))
    if task_file:
        tree_entries.append(tree_entry(task_file, b""))
    tree = api.call(
        "POST",
        f"{root}/git/trees",
        {"base_tree": revision, "tree": tree_entries},
    )
    if (
        not isinstance(tree, dict)
        or not isinstance(tree.get("sha"), str)
        or not COMMIT.fullmatch(tree["sha"])
    ):
        raise ClientError("GitHub returned an invalid tree")
    commit = api.call(
        "POST",
        f"{root}/git/commits",
        {
            "message": f"Apply AnzerAI patch for {kind} #{artifact['number']}",
            "tree": tree["sha"],
            "parents": [revision],
        },
    )
    if (
        not isinstance(commit, dict)
        or not isinstance(commit.get("sha"), str)
        or not COMMIT.fullmatch(commit["sha"])
    ):
        raise ClientError("GitHub returned an invalid commit")
    api.call(
        "POST",
        f"{root}/git/refs",
        {"ref": f"refs/heads/{branch}", "sha": commit["sha"]},
    )
    artifact = artifact | {
        "job_id": job_id,
        "verification": verification,
        "task_file": task_file,
        "result_file": result_file,
    }
    pull = api.call(
        "POST",
        f"{root}/pulls",
        {
            "title": f"AnzerAI: {kind} #{artifact['number']}",
            "head": branch,
            "base": base,
            "body": pull_body(artifact),
        },
    )
    if (
        not isinstance(pull, dict)
        or type(pull.get("number")) is not int
        or pull["number"] < 1
        or not isinstance(pull.get("html_url"), str)
        or not pull["html_url"].startswith("https://")
    ):
        raise ClientError("GitHub returned an invalid pull request")
    outcome = {
        "branch": branch,
        "pull_request": pull["number"],
        "url": pull["html_url"],
        "changed_files": sorted(updates),
    }
    if result_file is not None:
        outcome["result_file"] = result_file
    return outcome
