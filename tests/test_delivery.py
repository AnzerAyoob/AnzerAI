import base64
import hashlib
import io
import json
import os
import unittest
from email.message import Message
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from anzerai_client.api import ClientError
from anzerai_client.delivery import apply_hunks, deliver, parse_patch, safe_path

TOKEN = "ghs_" + "a" * 36
REVISION = "a" * 40
JOB_ID = "b1f0121c-3d8a-4fca-9d08-e31f1b20a8a1"
BASELINE = "line one\nline two\nline three\n"
PATCH = (
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,3 +1,4 @@\n"
    " line one\n"
    "+line two and a half\n"
    " line two\n"
    " line three\n"
)
UPDATED = "line one\nline two and a half\nline two\nline three\n"
JOB = {
    "id": JOB_ID,
    "receipt_id": "9f4a5e4b-3d8a-4fca-9d08-e31f1b20a8a1",
    "repository": "example/project",
    "kind": "issue",
    "number": 7,
    "job_type": "repository_patch",
    "status": "succeeded",
    "attempt_count": 1,
    "max_attempts": 3,
    "failure_category": None,
    "created_at": 1700000000,
    "scheduled_at": 1700000000,
    "started_at": 1700000001,
    "completed_at": 1700000002,
    "cancel_requested_at": None,
    "cancelled_at": None,
}
BRANCH = "anzerai/issue-7-" + JOB_ID[:8]


def sha(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def artifact(**changes):
    value = {
        "version": 1,
        "status": "patch_applied",
        "binding": {
            "revision": REVISION,
            "snapshot_digest": "c" * 64,
            "policy_version": 1,
            "provenance": "caller_supplied",
        },
        "summary": "Apply one line.",
        "reasoning_summary": "",
        "intended_paths": ["src/app.py"],
        "approved_paths": ["src/app.py"],
        "patch": PATCH,
        "patch_digest": sha(PATCH),
        "patch_stats": {"files": 1, "added_lines": 1, "removed_lines": 0},
        "changed_files": [
            {
                "path": "src/app.py",
                "before": {"sha256": sha(BASELINE), "bytes": len(BASELINE.encode())},
                "after": {"sha256": sha(UPDATED), "bytes": len(UPDATED.encode())},
            }
        ],
        "model": {"provider": "mock", "model": "mock-text"},
        "warnings": [],
        "limitations": [],
    }
    value.update(changes)
    return value


def response(payload, status=200):
    body = json.dumps(payload).encode("utf-8")
    result = io.BytesIO(body)
    result.status = status
    result.headers = Message()
    result.headers["Content-Type"] = "application/json"
    result.headers["Content-Length"] = str(len(body))
    return result


class FakeGitHub:
    def __init__(self, *, baseline=BASELINE, branch_exists=False, branch=BRANCH):
        self.baseline = baseline
        self.branch_exists = branch_exists
        self.branch = branch
        self.calls = []

    def open(self, request, timeout=None):
        method = request.get_method()
        url = request.full_url
        body = json.loads(request.data) if request.data else None
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(request.header_items()),
                "body": body,
            }
        )
        prefix = "https://api.github.com/repos/example/project"
        if method == "GET" and url == prefix:
            return response({"full_name": "example/project", "default_branch": "main"})
        if method == "GET" and url == prefix + "/git/ref/heads/" + self.branch:
            if self.branch_exists:
                return response({"ref": "refs/heads/" + self.branch})
            raise HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b"{}"))
        if method == "GET" and url.startswith(prefix + "/contents/src/app.py?ref="):
            content = base64.b64encode(self.baseline.encode()).decode()
            lines = [
                content[index : index + 60] for index in range(0, len(content), 60)
            ]
            return response(
                {"type": "file", "encoding": "base64", "content": "\n".join(lines)}
            )
        if method == "POST" and url == prefix + "/git/blobs":
            return response({"sha": "1" * 40})
        if method == "POST" and url == prefix + "/git/trees":
            return response({"sha": "2" * 40})
        if method == "POST" and url == prefix + "/git/commits":
            return response({"sha": "3" * 40})
        if method == "POST" and url == prefix + "/git/refs":
            return response({"ref": body["ref"]})
        if method == "POST" and url == prefix + "/pulls":
            return response(
                {
                    "number": 12,
                    "html_url": "https://github.com/example/project/pull/12",
                }
            )
        raise AssertionError(f"unexpected request: {method} {url}")

    def methods(self):
        return [call["method"] for call in self.calls]

    def posts(self):
        return [call for call in self.calls if call["method"] == "POST"]


class PatchTests(unittest.TestCase):
    def test_parse_and_apply_strict_patch(self):
        parsed = parse_patch(PATCH)
        self.assertEqual(list(parsed), ["src/app.py"])
        self.assertEqual(apply_hunks(BASELINE, parsed["src/app.py"]), UPDATED)

    def test_context_mismatch_is_rejected(self):
        with self.assertRaises(ClientError):
            apply_hunks(
                "line one\nchanged\nline three\n", parse_patch(PATCH)["src/app.py"]
            )

    def test_unsupported_diffs_and_paths_are_rejected(self):
        for text in (
            "",
            "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,1 @@\n+x\n",
            "--- a/old.py\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-x\n",
            "--- a/src/app.py\n+++ b/other.py\n@@ -1,1 +1,1 @@\n-a\n+b\n",
            PATCH + PATCH,
            PATCH.replace("@@ -1,3 +1,4 @@", "@@ -1,3 +1,9 @@"),
            PATCH.replace("--- a/src/app.py", "--- a/../app.py"),
            PATCH.replace("src/app.py", ".github/workflows/ci.yml"),
            PATCH + "--- a/src/app.py\n+++ b/src/app.py\n@@ -1,1 +1,1 @@\n-a\n+b\n",
        ):
            with self.subTest(text=text[:40]), self.assertRaises(ClientError):
                parse_patch(text)
        for path in (
            "",
            "/abs.py",
            "a/../b.py",
            ".github/x.yml",
            ".git/config",
            "a/",
            "a//b",
        ):
            with self.subTest(path=path), self.assertRaises(ClientError):
                safe_path(path)

    def test_missing_trailing_newline_is_rejected(self):
        with self.assertRaises(ClientError):
            apply_hunks(
                "line one\nline two\nline three", parse_patch(PATCH)["src/app.py"]
            )


class DeliverTests(unittest.TestCase):
    def make_document(self, **changes):
        document = {
            "job": JOB,
            "provider": "mock",
            "model": "mock-text",
            "result": artifact(),
            "requests": [],
        }
        document.update(changes)
        return document

    def test_creates_branch_commit_and_pull_request(self):
        github = FakeGitHub()
        outcome = deliver(
            self.make_document(),
            JOB_ID,
            TOKEN,
            repository="Example/Project",
            opener=github,
        )
        self.assertEqual(
            outcome,
            {
                "branch": BRANCH,
                "pull_request": 12,
                "url": "https://github.com/example/project/pull/12",
                "changed_files": ["src/app.py"],
            },
        )
        self.assertEqual(
            github.methods(),
            ["GET", "GET", "GET", "POST", "POST", "POST", "POST", "POST"],
        )
        for call in github.calls:
            self.assertTrue(call["url"].startswith("https://api.github.com/"))
            self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        blob, tree, commit, ref, pull = [call["body"] for call in github.posts()]
        self.assertEqual(base64.b64decode(blob["content"]).decode(), UPDATED)
        self.assertEqual(blob["encoding"], "base64")
        self.assertEqual(tree["base_tree"], REVISION)
        self.assertEqual(
            tree["tree"],
            [{"path": "src/app.py", "mode": "100644", "type": "blob", "sha": "1" * 40}],
        )
        self.assertEqual(commit["parents"], [REVISION])
        self.assertIn("#7", commit["message"])
        self.assertEqual(commit["tree"], "2" * 40)
        self.assertEqual(ref, {"ref": "refs/heads/" + BRANCH, "sha": "3" * 40})
        self.assertEqual(
            (pull["title"], pull["head"], pull["base"]),
            ("AnzerAI: issue #7", BRANCH, "main"),
        )
        self.assertIn("Fixes #7", pull["body"])
        self.assertIn("src/app.py", pull["body"])
        self.assertNotIn(TOKEN, json.dumps(outcome))
        self.assertNotIn(TOKEN, pull["body"])

    def test_baseline_mismatch_stops_before_any_write(self):
        for document in (self.make_document(),):
            github = FakeGitHub(baseline="different\n")
            with self.assertRaises(ClientError):
                deliver(
                    document, JOB_ID, TOKEN, repository="example/project", opener=github
                )
            self.assertEqual(github.methods(), ["GET", "GET", "GET"])

    def test_existing_branch_stops_before_any_write(self):
        github = FakeGitHub(branch_exists=True)
        with self.assertRaisesRegex(ClientError, "already exists"):
            deliver(
                self.make_document(),
                JOB_ID,
                TOKEN,
                repository="example/project",
                opener=github,
            )
        self.assertEqual(github.methods(), ["GET", "GET"])

    def test_after_hash_mismatch_stops_before_any_write(self):
        changed = artifact()["changed_files"]
        changed[0]["after"]["sha256"] = "d" * 64
        document = self.make_document(result=artifact(changed_files=changed))
        github = FakeGitHub()
        with self.assertRaises(ClientError):
            deliver(
                document, JOB_ID, TOKEN, repository="example/project", opener=github
            )
        self.assertEqual(github.methods(), ["GET", "GET", "GET"])

    def test_invalid_documents_and_tokens_are_rejected(self):
        bad_documents = [
            self.make_document(job=JOB | {"status": "failed"}),
            self.make_document(job=JOB | {"job_type": "lifecycle_check"}),
            self.make_document(job=JOB | {"kind": "pull_request"}),
            self.make_document(job=JOB | {"repository": "example/other"}),
            self.make_document(result=artifact(patch_digest="0" * 64)),
            self.make_document(result=artifact(status="patch_applied ")),
            self.make_document(result=artifact(approved_paths=[])),
            self.make_document(result=artifact(patch=PATCH + PATCH)),
        ]
        for document in bad_documents:
            github = FakeGitHub()
            with self.subTest(document=list(document)), self.assertRaises(ClientError):
                deliver(
                    document, JOB_ID, TOKEN, repository="example/project", opener=github
                )
            self.assertEqual(github.calls, [])
        with self.assertRaises(ClientError):
            deliver(self.make_document(), JOB_ID, "short", repository="example/project")
        with self.assertRaises(ClientError):
            deliver(self.make_document(), JOB_ID, TOKEN, repository="")

    def test_deliver_command_reads_result_file_and_requires_token(self):
        from anzerai_client.__main__ import main

        directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / "result.json").write_text(
            json.dumps(self.make_document()), encoding="utf-8"
        )
        previous = Path.cwd()
        stderr = StringIO()
        os.chdir(directory.name)
        try:
            with (
                patch(
                    "sys.argv",
                    ["anzerai", "deliver-github", JOB_ID, "--result", "result.json"],
                ),
                patch.dict(
                    "os.environ",
                    {"GITHUB_REPOSITORY": "example/project", "GITHUB_TOKEN": ""},
                ),
                patch("sys.stderr", stderr),
                self.assertRaises(SystemExit) as exit_code,
            ):
                main()
            self.assertEqual(exit_code.exception.code, 1)
            self.assertIn("GITHUB_TOKEN", stderr.getvalue())
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
