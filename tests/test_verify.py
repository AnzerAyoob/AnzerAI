import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_delivery import (
    JOB,
    JOB_ID,
    PATCH,
    TOKEN,
    FakeGitHub,
    artifact,
    sha,
)

from anzerai_client.api import ClientError
from anzerai_client.verify import (
    bounded_failure,
    command_environment,
    mask_output,
    read_task_file,
    verify_and_repair,
    write_document,
)

BASELINE = "line one\nline two\nline three\n"
REPAIRED = "line one\nline repaired\nline two\nline three\n"
REPAIR_PATCH = (
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,3 +1,4 @@\n"
    " line one\n"
    "+line repaired\n"
    " line two\n"
    " line three\n"
)
REPAIR_JOB_ID = "c2f0121c-3d8a-4fca-9d08-e31f1b20a8a1"
REPAIR_JOB = JOB | {"id": REPAIR_JOB_ID, "receipt_id": JOB["receipt_id"]}


def repair_artifact():
    return artifact(
        patch=REPAIR_PATCH,
        patch_digest=sha(REPAIR_PATCH),
        changed_files=[
            {
                "path": "src/app.py",
                "before": {"sha256": sha(BASELINE), "bytes": len(BASELINE.encode())},
                "after": {"sha256": sha(REPAIRED), "bytes": len(REPAIRED.encode())},
            }
        ],
        repair={
            "round": 1,
            "source_job_id": JOB_ID,
            "failure_digest": "e" * 64,
        },
    )


def document(artifact_value=None, job=None):
    return {
        "job": job or JOB,
        "provider": "mock",
        "model": "mock-text",
        "result": artifact_value or artifact(),
        "requests": [],
    }


class FakeClient:
    def __init__(self, repairs=None):
        self.repairs = list(repairs or [])
        self.calls = []

    def enqueue_repair(self, receipt_id, provider, provider_key, **fields):
        self.calls.append(
            {"receipt_id": receipt_id, "provider": provider, "key": provider_key}
            | fields
        )
        return {"id": REPAIR_JOB_ID}

    def execution(self, job_id):
        return self.repairs.pop(0)


class VerifyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source"
        (self.source / "src").mkdir(parents=True)
        (self.source / "src" / "app.py").write_text(BASELINE, encoding="utf-8")
        (self.source / ".git").mkdir()
        (self.source / ".git" / "config").write_text("secret", encoding="utf-8")
        self.workspaces = self.root / "workspaces"
        self.workspaces.mkdir()

    def verify(self, client, command, **overrides):
        return verify_and_repair(
            overrides.pop("document", document()),
            overrides.pop("job_id", JOB_ID),
            repository=overrides.pop("repository", "example/project"),
            source=overrides.pop("source", self.source),
            command=command,
            task="Fix the issue",
            snapshot={"version": 1},
            client=client,
            provider_key=overrides.pop("provider_key", ""),
            workspace_parent=self.workspaces,
            wait=overrides.pop(
                "wait", lambda job_id: document(repair_artifact(), REPAIR_JOB)
            ),
            secrets=overrides.pop("secrets", ()),
            **overrides,
        )

    def test_passing_command_applies_patch_in_copy_and_reports(self):
        client = FakeClient()
        final, report = self.verify(client, "grep -q 'line two and a half' src/app.py")
        self.assertEqual(final["job"]["id"], JOB_ID)
        self.assertEqual(
            report,
            {
                "version": 1,
                "status": "passed",
                "job_id": JOB_ID,
                "rounds": 0,
                "command_sha256": sha("grep -q 'line two and a half' src/app.py"),
                "attempts": [
                    {
                        "round": 0,
                        "job_id": JOB_ID,
                        "passed": True,
                        "exit_code": 0,
                        "timed_out": False,
                        "duration_seconds": report["attempts"][0]["duration_seconds"],
                    }
                ],
            },
        )
        self.assertEqual(client.calls, [])
        self.assertEqual(
            (self.source / "src" / "app.py").read_text(encoding="utf-8"), BASELINE
        )
        self.assertEqual(list(self.workspaces.iterdir()), [])

    def test_failed_verification_requests_repair_and_passes_on_round_one(self):
        client = FakeClient()
        command = (
            "grep -q 'line repaired' src/app.py || "
            "{ echo 'FAIL ghs_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'; exit 1; }"
        )
        final, report = self.verify(
            client,
            command,
            provider_key="fixture-provider-key",
            secrets=("fixture-provider-key",),
        )
        self.assertEqual(final["job"]["id"], REPAIR_JOB_ID)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["job_id"], REPAIR_JOB_ID)
        self.assertEqual(report["rounds"], 1)
        self.assertEqual(
            [attempt["passed"] for attempt in report["attempts"]], [False, True]
        )
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertEqual(call["receipt_id"], JOB["receipt_id"])
        self.assertEqual(call["provider"], "mock")
        self.assertEqual(call["key"], "fixture-provider-key")
        self.assertEqual(call["source_job_id"], JOB_ID)
        self.assertEqual(call["previous_patch"], PATCH)
        self.assertEqual(call["task"], "Fix the issue")
        self.assertEqual(call["context"], {"version": 1})
        self.assertNotIn("ghs_", call["failure"])
        self.assertIn("[redacted]", call["failure"])

    def test_failed_verification_stops_after_max_rounds(self):
        client = FakeClient()
        final, report = self.verify(client, "echo still broken; exit 3", max_rounds=1)
        self.assertEqual(final["job"]["id"], REPAIR_JOB_ID)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["rounds"], 1)
        self.assertEqual(len(report["attempts"]), 2)
        self.assertEqual(report["attempts"][1]["exit_code"], 3)
        self.assertEqual(len(client.calls), 1)

    def test_failed_repair_job_is_reported_without_delivery(self):
        client = FakeClient()
        failed = document(job=REPAIR_JOB | {"status": "failed", "result": None})
        failed["result"] = None
        final, report = self.verify(
            client,
            "exit 1",
            wait=lambda job_id: failed,
        )
        self.assertEqual(report["status"], "repair_failed")
        self.assertEqual(report["job_id"], REPAIR_JOB_ID)
        self.assertEqual(final["job"]["status"], "failed")

    def test_timeout_is_reported_and_old_workspaces_are_removed(self):
        client = FakeClient()
        final, report = self.verify(client, "sleep 5", timeout_seconds=1, max_rounds=0)
        attempt = report["attempts"][0]
        self.assertFalse(attempt["passed"])
        self.assertTrue(attempt["timed_out"])
        self.assertIsNone(attempt["exit_code"])
        self.assertEqual(report["status"], "failed")
        self.assertEqual(list(self.workspaces.iterdir()), [])

    def test_command_environment_has_no_tokens_and_copy_skips_git(self):
        env = command_environment(
            {
                "PATH": "/usr/bin",
                "ANZERAI_PROVIDER_API_KEY": "secret",
                "GITHUB_TOKEN": "secret",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "secret",
                "HOME": "/home/runner",
            }
        )
        self.assertEqual(set(env), {"CI", "PYTHONDONTWRITEBYTECODE", "PATH", "HOME"})
        command = (
            'python3 -c "import os,sys; '
            "assert not os.path.exists('.git'); "
            "assert not any(k.startswith(('ANZERAI_','GITHUB_','ACTIONS_')) "
            'for k in os.environ)"'
        )
        client = FakeClient()
        with patch.dict(
            "os.environ",
            {"ANZERAI_PROVIDER_API_KEY": "secret", "GITHUB_TOKEN": "secret"},
        ):
            _, report = self.verify(client, command)
        self.assertEqual(report["status"], "passed")

    def test_changed_source_baseline_fails_before_any_command_runs(self):
        marker = self.source / "ran"
        (self.source / "src" / "app.py").write_text("different\n", encoding="utf-8")
        with self.assertRaisesRegex(ClientError, "baseline"):
            self.verify(FakeClient(), f"touch {marker.name}; exit 0")
        self.assertFalse((self.source / "ran").exists())

    def test_invalid_documents_commands_and_limits_are_rejected(self):
        client = FakeClient()
        for overrides in (
            {"command": ""},
            {"command": "x" * 2049},
            {"max_rounds": 5},
            {"max_rounds": True},
            {"timeout_seconds": 0},
            {"document": document(artifact(status="failed"))},
            {"job_id": REPAIR_JOB_ID},
        ):
            with (
                self.subTest(overrides=list(overrides)),
                self.assertRaises(ClientError),
            ):
                self.verify(client, overrides.pop("command", "true"), **overrides)
        with self.assertRaises(ClientError):
            self.verify(client, "true", repository="")
        self.assertEqual(client.calls, [])


class RepairClientTests(unittest.TestCase):
    def test_repair_request_payload_header_and_response_validation(self):
        from test_client import Response
        from test_job_client import ID, RECEIPT_ID, RECORD

        from anzerai_client.api import Client

        job = RECORD | {"job_type": "repository_patch"}
        client = Client(
            "https://api.example.test", "header.payload.signature", github=True
        )
        fields = {
            "task": "Fix the issue",
            "context": {"version": 1, "files": []},
            "source_job_id": ID,
            "failure": "FAIL: one test failed",
            "previous_patch": PATCH,
        }
        with patch.object(
            client.opener, "open", return_value=Response(job, 201)
        ) as send:
            self.assertEqual(
                client.enqueue_repair(RECEIPT_ID, "mock", "", **fields), job
            )
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.example.test/v7/repair")
        body = json.loads(request.data)
        self.assertEqual(body, {"receipt_id": RECEIPT_ID} | fields)
        self.assertIsNone(request.get_header("Anzerai-provider-key"))
        key = "fixture-provider-key"
        with patch.object(
            client.opener, "open", return_value=Response(job, 200)
        ) as send:
            client.enqueue_repair(RECEIPT_ID, "gemini", key, **fields)
        self.assertEqual(send.call_args.args[0].get_header("Anzerai-provider-key"), key)
        with self.assertRaises(ClientError):
            client.enqueue_repair(RECEIPT_ID, "mock", key, **fields)
        with self.assertRaises(ClientError):
            client.enqueue_repair(RECEIPT_ID, "gemini", "short", **fields)
        with self.assertRaises(ClientError):
            client.enqueue_repair(
                RECEIPT_ID, "mock", "", **(fields | {"source_job_id": "x"})
            )
        with self.assertRaises(ClientError):
            client.enqueue_repair(RECEIPT_ID, "mock", "", **(fields | {"failure": ""}))
        with self.assertRaises(ClientError):
            client.enqueue_repair(
                RECEIPT_ID, "mock", "", **(fields | {"previous_patch": "x" * 131073})
            )
        with patch.object(
            client.opener,
            "open",
            return_value=Response(
                job | {"receipt_id": "00000000-0000-0000-0000-000000000000"}
            ),
        ):
            with self.assertRaises(ClientError):
                client.enqueue_repair(RECEIPT_ID, "mock", "", **fields)


class ReportHelpersTests(unittest.TestCase):
    def test_masking_and_bounded_failure(self):
        text = mask_output(
            "ok ghs_" + "a" * 36 + " exact-secret-value", ("exact-secret-value",)
        )
        self.assertNotIn("ghs_", text)
        self.assertNotIn("exact-secret-value", text)
        failure = bounded_failure("x" * 9000, ())
        self.assertEqual(len(failure.encode()), 4000)
        self.assertEqual(
            bounded_failure(" \n", ()), "verification command failed without output"
        )

    def test_task_file_and_document_paths_stay_inside_workspace(self):
        directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        previous = Path.cwd()
        os.chdir(root)
        try:
            Path("task.txt").write_text(" Fix the issue \n", encoding="utf-8")
            self.assertEqual(read_task_file("task.txt"), "Fix the issue")
            write_document("verification.json", {"ok": True})
            self.assertEqual(
                json.loads(Path("verification.json").read_text()), {"ok": True}
            )
            for name in (
                "../task.txt",
                "secret.txt",
                "task.json",
                ".env.txt",
                "/tmp/a.txt",
            ):
                with self.subTest(name=name), self.assertRaises(ClientError):
                    read_task_file(name)
            Path("link.txt").symlink_to("task.txt")
            with self.assertRaises(ClientError):
                read_task_file("link.txt")
            with self.assertRaises(ClientError):
                write_document("missing/verification.json", {})
        finally:
            os.chdir(previous)


class DeliveryVerificationTests(unittest.TestCase):
    def report(self, **changes):
        value = {
            "version": 1,
            "status": "passed",
            "job_id": JOB_ID,
            "rounds": 0,
            "command_sha256": sha("pytest"),
            "attempts": [
                {
                    "round": 0,
                    "job_id": JOB_ID,
                    "passed": True,
                    "exit_code": 0,
                    "timed_out": False,
                    "duration_seconds": 1.5,
                }
            ],
        }
        value.update(changes)
        return value

    def test_pull_request_body_mentions_verification_and_repair(self):
        from anzerai_client.delivery import deliver

        github = FakeGitHub()
        deliver(
            document(),
            JOB_ID,
            TOKEN,
            repository="example/project",
            opener=github,
            verification=self.report(),
        )
        body = github.posts()[-1]["body"]["body"]
        self.assertIn("verification", body)
        self.assertIn("after 0 repair round", body)
        self.assertNotIn("not tested", body)

        repaired = repair_artifact()
        github = FakeGitHub()
        deliver(
            document(repaired),
            JOB_ID,
            TOKEN,
            repository="example/project",
            opener=github,
            verification=self.report(rounds=1),
        )
        body = github.posts()[-1]["body"]["body"]
        self.assertIn("Repair round: 1", body)
        self.assertIn("after 1 repair round", body)

    def test_report_must_match_the_job_rounds_and_shape(self):
        from anzerai_client.delivery import deliver

        invalid = [
            self.report(status="failed"),
            self.report(job_id=REPAIR_JOB_ID),
            self.report(rounds=1),
            self.report(extra="field"),
            self.report(attempts=[]),
            self.report(attempts=[self.report()["attempts"][0] | {"passed": False}]),
            self.report(attempts=[self.report()["attempts"][0] | {"exit_code": "0"}]),
        ]
        for report in invalid:
            github = FakeGitHub()
            with self.subTest(report=list(report)), self.assertRaises(ClientError):
                deliver(
                    document(),
                    JOB_ID,
                    TOKEN,
                    repository="example/project",
                    opener=github,
                    verification=report,
                )
            self.assertEqual(github.calls, [])
        with self.assertRaises(ClientError):
            deliver(
                document(),
                JOB_ID,
                TOKEN,
                repository="example/project",
                opener=FakeGitHub(),
                verification=self.report(rounds=1),
            )
        artifact_with_bad_repair = artifact(repair={"round": 1})
        github = FakeGitHub()
        with self.assertRaises(ClientError):
            deliver(
                document(artifact_with_bad_repair),
                JOB_ID,
                TOKEN,
                repository="example/project",
                opener=github,
            )
        self.assertEqual(github.calls, [])


if __name__ == "__main__":
    unittest.main()
