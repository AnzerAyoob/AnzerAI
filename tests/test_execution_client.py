import json
import unittest
from unittest.mock import patch

from test_client import Response
from test_job_client import ID, RECEIPT_ID, RECORD

from anzerai_client.api import Client, ClientError, wait_execution

JOB = RECORD | {"job_type": "repository_patch"}
GENERATION = {"provider": "mock", "model": "mock-text"}


class ExecutionClientTests(unittest.TestCase):
    def test_submit_and_retrieve_patch_job(self):
        client = Client(
            "https://api.example.test", "header.payload.signature", github=True
        )
        snapshot = {"version": 1, "files": []}
        with patch.object(
            client.opener, "open", return_value=Response(JOB, 201)
        ) as send:
            self.assertEqual(
                client.enqueue_execution(
                    RECEIPT_ID, GENERATION, "", task="Fix session", context=snapshot
                ),
                JOB,
            )
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.example.test/v6/execution")
        self.assertEqual(json.loads(request.data)["context"], snapshot)
        output = {
            "job": JOB,
            "provider": "mock",
            "model": "mock-text",
            "result": {"version": 1, "status": "patch_applied"},
            "requests": [],
        }
        with patch.object(client.opener, "open", return_value=Response(output)):
            self.assertEqual(client.execution(ID), output)
        with patch.object(client.opener, "open", return_value=Response(JOB)) as send:
            self.assertEqual(client.execution(ID, cancel=True), JOB)
        self.assertEqual(send.call_args.args[0].get_method(), "POST")
        self.assertTrue(send.call_args.args[0].full_url.endswith("/cancel"))

    def test_wait_execution_polls_until_terminal_state(self):
        class Sequence:
            def __init__(self, statuses):
                self.statuses = list(statuses)
                self.calls = 0

            def execution(self, job_id):
                self.assert_id = job_id
                status = self.statuses[self.calls]
                self.calls += 1
                return {
                    "job": JOB | {"status": status},
                    "provider": "mock",
                    "model": "mock-text",
                    "result": None,
                    "requests": [],
                }

        now = [0.0]
        sleeps = []

        def sleep_fn(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        sequence = Sequence(["queued", "running", "succeeded"])
        result = wait_execution(
            sequence, ID, 30, 3, sleep_fn=sleep_fn, clock=lambda: now[0]
        )
        self.assertEqual(result["job"]["status"], "succeeded")
        self.assertEqual((sequence.calls, sleeps), (3, [3, 3]))
        cancelled = wait_execution(
            Sequence(["cancelling", "cancelled"]),
            ID,
            30,
            0.5,
            sleep_fn=sleep_fn,
            clock=lambda: now[0],
        )
        self.assertEqual(cancelled["job"]["status"], "cancelled")
        timed = Sequence(["queued"] * 10)
        timed_sleeps = []
        with self.assertRaises(ClientError):
            wait_execution(
                timed,
                ID,
                5,
                3,
                sleep_fn=timed_sleeps.append,
                clock=lambda: now[0] + sum(timed_sleeps),
            )
        self.assertEqual((timed.calls, timed_sleeps), (3, [3, 2]))
        for timeout, poll in ((0, 1), (3601, 1), (10, 0), (10, 61)):
            with (
                self.subTest(timeout=timeout, poll=poll),
                self.assertRaises(ClientError),
            ):
                wait_execution(Sequence(["queued"]), ID, timeout, poll)

    def test_patch_failure_categories_are_accepted(self):
        client = Client(
            "https://api.example.test", "header.payload.signature", github=True
        )
        job = JOB | {"status": "failed", "failure_category": "patch_rejected"}
        output = {
            "job": job,
            "provider": "mock",
            "model": "mock-text",
            "result": None,
            "requests": [],
        }
        with patch.object(client.opener, "open", return_value=Response(output)):
            self.assertIsNone(client.execution(ID)["result"])
