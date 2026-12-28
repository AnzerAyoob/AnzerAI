import base64
import json
import os
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_delivery import JOB, JOB_ID, TOKEN, FakeGitHub, artifact, sha

from anzerai_client.api import ClientError
from anzerai_client.delivery import deliver, result_markdown
from anzerai_client.taskfile import (
    read_task_markdown,
    result_path,
    task_path,
    write_task_copy,
)

TASK_JOB = JOB | {"kind": "task", "number": 9}
TASK_BRANCH = "anzerai/task-9-" + JOB_ID[:8]
REPORT = {
    "version": 1,
    "status": "passed",
    "job_id": JOB_ID,
    "rounds": 1,
    "command_sha256": sha("python3 -m unittest"),
    "attempts": [
        {
            "round": 0,
            "job_id": JOB_ID,
            "passed": False,
            "exit_code": 1,
            "timed_out": False,
            "duration_seconds": 0.5,
        },
        {
            "round": 1,
            "job_id": JOB_ID,
            "passed": True,
            "exit_code": 0,
            "timed_out": False,
            "duration_seconds": 0.4,
        },
    ],
}


def task_artifact():
    return artifact(
        repair={"round": 1, "source_job_id": JOB_ID, "failure_digest": "e" * 64}
    )


def task_document():
    return {
        "job": TASK_JOB,
        "provider": "mock",
        "model": "mock-text",
        "result": task_artifact(),
        "requests": [],
    }


class TaskFileTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)

    def test_reads_markdown_prompt_and_derives_result_path(self):
        (self.root / "docs").mkdir()
        (self.root / "docs" / "fix login.md").write_text(
            "# Fix login\n\nMake the login test pass.\n", encoding="utf-8"
        )
        task_file, prompt = read_task_markdown("docs/fix login.md")
        self.assertEqual(task_file, "docs/fix login.md")
        self.assertEqual(prompt, "# Fix login\n\nMake the login test pass.")
        self.assertEqual(result_path(task_file), "docs/fix login.result.md")
        self.assertEqual(result_path("anzerai-task.md"), "anzerai-task.result.md")

    def test_rejects_unsafe_paths_and_oversized_or_empty_files(self):
        Path("task.md").write_text("Fix it", encoding="utf-8")
        Path("empty.md").write_text("  \n", encoding="utf-8")
        Path("big.md").write_bytes(b"x" * 1901)
        Path("bad.md").write_bytes(b"\xff\xfe")
        Path("nul.md").write_bytes(b"fix\x00it")
        for name in (
            "",
            "task.txt",
            "/task.md",
            "../task.md",
            "docs//task.md",
            ".github/workflows/task.md",
            "secret.md",
            ".env.md",
            "a/../task.md",
            "missing.md",
        ):
            with self.subTest(name=name), self.assertRaises(ClientError):
                read_task_markdown(name)
        for name in ("empty.md", "big.md", "bad.md", "nul.md"):
            with self.subTest(name=name), self.assertRaises(ClientError):
                read_task_markdown(name)
        Path("link.md").symlink_to("task.md")
        with self.assertRaises(ClientError):
            read_task_markdown("link.md")
        with self.assertRaises(ClientError):
            task_path("x" * 241)
        long_name = "a" * 99 + "/" + "b" * 96 + "/" + "c" * 38 + ".md"
        with self.assertRaises(ClientError):
            result_path(long_name)

    def test_task_copy_and_task_read_command(self):
        Path("anzerai-task.md").write_text("  Fix the test\n", encoding="utf-8")
        from anzerai_client.__main__ import main

        stdout = StringIO()
        with (
            patch(
                "sys.argv",
                [
                    "anzerai",
                    "task-read",
                    "--file",
                    "anzerai-task.md",
                    "--output",
                    "task.txt",
                ],
            ),
            patch("sys.stdout", stdout),
        ):
            self.assertEqual(main(), 0)
        output = json.loads(stdout.getvalue())
        self.assertEqual(
            output,
            {
                "task_file": "anzerai-task.md",
                "result_file": "anzerai-task.result.md",
                "bytes": len(b"Fix the test"),
            },
        )
        self.assertEqual(Path("task.txt").read_text(encoding="utf-8"), "Fix the test")
        for name in (
            "../task.txt",
            "task.json",
            "secret.txt",
            ".env.txt",
            "/tmp/a.txt",
        ):
            with self.subTest(name=name), self.assertRaises(ClientError):
                write_task_copy(name, "Fix the test")
        Path("out-link.txt").symlink_to("task.txt")
        with self.assertRaises(ClientError):
            write_task_copy("out-link.txt", "Fix the test")

    def test_task_delivery_commits_result_markdown_and_opens_task_pull_request(self):
        github = FakeGitHub(branch=TASK_BRANCH)
        outcome = deliver(
            task_document(),
            JOB_ID,
            TOKEN,
            repository="example/project",
            opener=github,
            verification=REPORT,
            result_file="anzerai-task.result.md",
            task_file="anzerai-task.md",
        )
        self.assertEqual(
            outcome,
            {
                "branch": TASK_BRANCH,
                "pull_request": 12,
                "url": "https://github.com/example/project/pull/12",
                "changed_files": ["src/app.py"],
                "result_file": "anzerai-task.result.md",
            },
        )
        patch_blob, notes_blob, task_blob, tree, commit, ref, pull = [
            call["body"] for call in github.posts()
        ]
        self.assertEqual(
            tree["tree"],
            [
                {
                    "path": "src/app.py",
                    "mode": "100644",
                    "type": "blob",
                    "sha": "1" * 40,
                },
                {
                    "path": "anzerai-task.result.md",
                    "mode": "100644",
                    "type": "blob",
                    "sha": "1" * 40,
                },
                {
                    "path": "anzerai-task.md",
                    "mode": "100644",
                    "type": "blob",
                    "sha": "1" * 40,
                },
            ],
        )
        self.assertEqual(
            base64.b64decode(patch_blob["content"]).decode(),
            "line one\nline two and a half\nline two\nline three\n",
        )
        self.assertEqual(base64.b64decode(task_blob["content"]), b"")
        notes = base64.b64decode(notes_blob["content"]).decode()
        self.assertIn("# AnzerAI result", notes)
        self.assertIn("| 1 | " + JOB_ID + " | passed | 0 | 0.4 |", notes)
        self.assertEqual(commit["message"], "Apply AnzerAI patch for task #9")
        self.assertEqual(ref, {"ref": "refs/heads/" + TASK_BRANCH, "sha": "3" * 40})
        self.assertEqual(pull["title"], "AnzerAI: task #9")
        self.assertIn(
            "- Task file (emptied in this pull request): `anzerai-task.md`",
            pull["body"],
        )
        self.assertIn("- Result notes: `anzerai-task.result.md`", pull["body"])
        self.assertNotIn("Fixes #", pull["body"])
        self.assertIn("Repair round: 1", pull["body"])

    def test_result_markdown_lists_attempts_and_limits(self):
        text = result_markdown(
            {
                "job_id": JOB_ID,
                "kind": "task",
                "number": 9,
                "provider": "mock",
                "model": "mock-text",
                "digest": "f" * 64,
                "files": {"src/app.py": {}},
                "verification": REPORT,
            },
            "anzerai-task.md",
        )
        self.assertIn("# AnzerAI result", text)
        self.assertIn("- Task file: `anzerai-task.md`", text)
        self.assertIn("after 1 repair round(s)", text)
        self.assertIn("| 0 | " + JOB_ID + " | failed | 1 | 0.5 |", text)
        self.assertIn("| 1 | " + JOB_ID + " | passed | 0 | 0.4 |", text)
        self.assertIn("Review this change before merging.", text)
        for result_file in (
            "src/app.py",
            "anzerai-task.md",
            ".github/result.md",
            "secret.md",
            "../result.md",
            "result.txt",
        ):
            github = FakeGitHub(branch=TASK_BRANCH)
            with self.subTest(result_file=result_file), self.assertRaises(ClientError):
                deliver(
                    task_document(),
                    JOB_ID,
                    TOKEN,
                    repository="example/project",
                    opener=github,
                    result_file=result_file,
                    task_file="anzerai-task.md",
                )
            self.assertEqual(github.calls, [])
        for task_file in (".github/workflows/anzerai.yml", "../anzerai-task.md"):
            github = FakeGitHub(branch=TASK_BRANCH)
            with self.subTest(task_file=task_file), self.assertRaises(ClientError):
                deliver(
                    task_document(),
                    JOB_ID,
                    TOKEN,
                    repository="example/project",
                    opener=github,
                    result_file="anzerai-task.result.md",
                    task_file=task_file,
                )
            self.assertEqual(github.calls, [])


if __name__ == "__main__":
    unittest.main()
