import hashlib
import json
import socket
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from anzerai_client.api import Client, ClientError
from anzerai_client.bridge import BridgeConfig, RateLimiter, create_server

KEY = "k" * 40
TOKEN = "t" * 43
DIGEST = hashlib.sha256(KEY.encode()).hexdigest()
UUID = "9f4a5e4b-3d8a-4fca-9d08-e31f1b20a8a1"
JOB = {
    "id": UUID,
    "status": "authorized",
    "repository": "example/project",
    "kind": "issue",
    "number": 7,
}
ENV = {
    "ANZERAI_CORE_URL": "http://127.0.0.1:9",
    "ANZERAI_BRIDGE_KEYS": json.dumps({"example/project": DIGEST}),
}


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class FakeCore:
    def __init__(self, status=200, reply=None):
        self.status = status
        self.reply = {"ok": True} if reply is None else reply
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def handle_any(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                owner.requests.append(
                    {
                        "method": method,
                        "path": self.path,
                        "headers": {
                            name.lower(): value for name, value in self.headers.items()
                        },
                        "body": body,
                    }
                )
                payload = (
                    owner.reply
                    if isinstance(owner.reply, bytes)
                    else json.dumps(owner.reply).encode("utf-8")
                )
                self.send_response(owner.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                self.handle_any("GET")

            def do_POST(self) -> None:
                self.handle_any("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()

    @property
    def port(self) -> int:
        return self.server.server_port

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self.addCleanup(self.core.close)
        self.config = BridgeConfig(
            "http",
            "127.0.0.1",
            self.core.port,
            {"example/project": DIGEST},
            TOKEN,
            1024,
        )
        self.start(self.config)

    def start(self, config: BridgeConfig) -> None:
        self.server = create_server(config, 0)
        self.port = self.server.server_port
        worker = Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}
        )
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, *, headers=None, key=KEY):
        request_headers = {"Authorization": "Bearer header.payload.signature"}
        if key is not None:
            request_headers["AnzerAI-API-Key"] = key
        if isinstance(body, dict):
            body = json.dumps(body)
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_configuration_validation_and_parsing(self):
        self.assertEqual(
            BridgeConfig.from_environment(ENV).keys, {"example/project": DIGEST}
        )
        https = BridgeConfig.from_environment(
            ENV | {"ANZERAI_CORE_URL": "https://core.example.test"}
        )
        self.assertEqual((https.core_scheme, https.core_port), ("https", 443))
        configured = BridgeConfig.from_environment(
            ENV
            | {
                "ANZERAI_BRIDGE_TOKEN": TOKEN,
                "ANZERAI_BRIDGE_MAX_BYTES": "1024",
                "ANZERAI_BRIDGE_RATE_LIMIT": "5",
                "ANZERAI_BRIDGE_RATE_WINDOW": "10",
            }
        )
        self.assertEqual((configured.token, configured.max_bytes), (TOKEN, 1024))
        self.assertEqual((configured.rate_limit, configured.rate_window), (5, 10))
        for changes in (
            {"ANZERAI_CORE_URL": ""},
            {"ANZERAI_CORE_URL": "http://core.example.test"},
            {"ANZERAI_CORE_URL": "https://core.example.test/path"},
            {"ANZERAI_CORE_URL": "https://user@core.example.test"},
            {"ANZERAI_CORE_URL": "https://core.example.test?"},
            {"ANZERAI_BRIDGE_KEYS": ""},
            {"ANZERAI_BRIDGE_KEYS": "[]"},
            {"ANZERAI_BRIDGE_KEYS": json.dumps({"example/project": "0" * 63})},
            {
                "ANZERAI_BRIDGE_KEYS": json.dumps(
                    {"example/project": DIGEST, "example/other": DIGEST}
                )
            },
            {"ANZERAI_BRIDGE_TOKEN": "short"},
            {"ANZERAI_BRIDGE_TOKEN": "t" * 42 + "!"},
            {"ANZERAI_BRIDGE_MAX_BYTES": "100"},
            {"ANZERAI_BRIDGE_MAX_BYTES": str(4 * 1048576 + 1)},
            {"ANZERAI_BRIDGE_RATE_LIMIT": "0"},
            {"ANZERAI_BRIDGE_RATE_LIMIT": "100001"},
            {"ANZERAI_BRIDGE_RATE_LIMIT": "x"},
            {"ANZERAI_BRIDGE_RATE_WINDOW": "0"},
            {"ANZERAI_BRIDGE_RATE_WINDOW": "3601"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                BridgeConfig.from_environment(ENV | changes)

    def test_healthz_is_public(self):
        self.assertEqual(
            self.request("GET", "/healthz", key=None), (200, {"status": "ok"})
        )
        self.assertEqual(self.core.requests, [])

    def test_requires_a_valid_bridge_key(self):
        for key in (None, "x" * 40, "short"):
            with self.subTest(key=key):
                self.assertEqual(
                    self.request("POST", "/v2/jobs", {}, key=key),
                    (401, {"error": "unauthorized"}),
                )
        self.assertEqual(self.core.requests, [])

    def test_forwards_admission_request_without_bridge_key(self):
        self.core.status = 201
        self.core.reply = {"id": UUID}
        body = {"repository": "example/project", "kind": "issue", "number": 7}
        self.assertEqual(self.request("POST", "/v2/jobs", body), (201, {"id": UUID}))
        sent = self.core.requests[0]
        self.assertEqual((sent["method"], sent["path"]), ("POST", "/v2/jobs"))
        self.assertEqual(json.loads(sent["body"]), body)
        self.assertEqual(
            sent["headers"]["authorization"], "Bearer header.payload.signature"
        )
        self.assertEqual(sent["headers"]["anzerai-bridge"], TOKEN)
        self.assertEqual(sent["headers"]["content-type"], "application/json")
        self.assertNotIn("anzerai-api-key", sent["headers"])

    def test_provider_key_only_forwarded_on_enqueue(self):
        path = "/v6/execution"
        status, _ = self.request(
            "POST",
            path,
            {"receipt_id": UUID},
            headers={"AnzerAI-Provider-Key": "secret-provider-key"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            self.core.requests[0]["headers"]["anzerai-provider-key"],
            "secret-provider-key",
        )
        self.core.requests.clear()
        for method, target in (
            ("GET", path + "/" + UUID),
            ("POST", "/v3/jobs"),
            ("POST", path + "/" + UUID + "/cancel"),
        ):
            with self.subTest(target=target):
                self.assertEqual(
                    self.request(
                        method, target, None, headers={"AnzerAI-Provider-Key": "x" * 12}
                    ),
                    (400, {"error": "invalid_credential"}),
                )
        self.assertEqual(self.core.requests, [])

    def test_forwards_status_and_cancel(self):
        path = "/v6/execution/" + UUID
        self.assertEqual(self.request("GET", path), (200, {"ok": True}))
        self.assertEqual(
            (self.core.requests[0]["method"], self.core.requests[0]["path"]),
            ("GET", path),
        )
        self.assertEqual(self.core.requests[0]["body"], b"")
        self.assertEqual(self.request("POST", path + "/cancel"), (200, {"ok": True}))
        self.assertEqual(
            (
                self.core.requests[1]["method"],
                self.core.requests[1]["path"],
                self.core.requests[1]["body"],
            ),
            ("POST", path + "/cancel", b""),
        )
        self.assertEqual(
            self.request("POST", path + "/cancel", "{}"),
            (400, {"error": "invalid_request"}),
        )

    def test_rejects_unknown_routes_and_queries(self):
        for method, path in (
            ("POST", "/v1/jobs"),
            ("GET", "/v1/jobs"),
            ("GET", "/v2/jobs"),
            ("POST", "/v2/jobs/" + UUID),
            ("GET", "/v2/jobs/" + UUID + "?x=1"),
            ("GET", "/v9/analysis/" + UUID),
            ("GET", "/v6/execution/" + UUID + "/extra"),
            ("POST", "/healthz"),
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    self.request(method, path, None), (404, {"error": "not_found"})
                )
        self.assertEqual(self.core.requests, [])

    def test_rate_limit_is_per_key_and_returns_retry_after(self):
        other_key = "m" * 40
        config = BridgeConfig(
            "http",
            "127.0.0.1",
            self.core.port,
            {
                "example/project": DIGEST,
                "example/other": hashlib.sha256(other_key.encode()).hexdigest(),
            },
            TOKEN,
            1024,
            2,
            60,
        )
        self.start(config)
        for _ in range(2):
            self.assertEqual(self.request("GET", "/v2/jobs/" + UUID)[0], 200)
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(
                "GET",
                "/v2/jobs/" + UUID,
                headers={
                    "Authorization": "Bearer header.payload.signature",
                    "AnzerAI-API-Key": KEY,
                },
            )
            response = connection.getresponse()
            self.assertEqual(
                (response.status, json.loads(response.read())),
                (429, {"error": "rate_limited"}),
            )
            retry = response.getheader("Retry-After")
            self.assertTrue(retry is not None and retry.isdigit())
            self.assertGreaterEqual(int(retry), 1)
        finally:
            connection.close()
        self.assertEqual(len(self.core.requests), 2)
        self.assertEqual(self.request("GET", "/v2/jobs/" + UUID, key=other_key)[0], 200)

    def test_rate_window_resets(self):
        now = [100.0]
        limiter = RateLimiter(2, 10, clock=lambda: now[0])
        self.assertEqual(limiter.check("example/project"), (True, 0))
        self.assertEqual(limiter.check("example/project"), (True, 0))
        self.assertEqual(limiter.check("example/project"), (False, 10))
        now[0] = 110.0
        self.assertEqual(limiter.check("example/project"), (True, 0))

    def test_body_limits_and_chunked_bodies(self):
        self.assertEqual(
            self.request("POST", "/v2/jobs", "x" * 1025),
            (413, {"error": "request_too_large"}),
        )
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.putrequest("POST", "/v2/jobs")
            connection.putheader("AnzerAI-API-Key", KEY)
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Transfer-Encoding", "chunked")
            connection.endheaders()
            connection.send(b"2\r\n{}\r\n0\r\n\r\n")
            response = connection.getresponse()
            self.assertEqual(
                (response.status, json.loads(response.read())),
                (400, {"error": "invalid_request"}),
            )
        finally:
            connection.close()
        self.assertEqual(self.core.requests, [])

    def test_forwards_core_errors_and_statuses(self):
        self.core.status = 429
        self.core.reply = {"error": "rate_limited"}
        self.assertEqual(
            self.request("POST", "/v2/jobs", {}),
            (429, {"error": "rate_limited"}),
        )

    def test_invalid_upstream_response_returns_502(self):
        self.core.reply = b"not json"
        self.assertEqual(
            self.request("GET", "/v2/jobs/" + UUID),
            (502, {"error": "upstream_invalid"}),
        )

    def test_unreachable_core_returns_502(self):
        config = BridgeConfig(
            "http", "127.0.0.1", closed_port(), {"example/project": DIGEST}, TOKEN
        )
        self.start(config)
        self.assertEqual(
            self.request("GET", "/v2/jobs/" + UUID),
            (502, {"error": "upstream_unavailable"}),
        )

    def test_bridge_token_is_optional(self):
        config = BridgeConfig(
            "http", "127.0.0.1", self.core.port, {"example/project": DIGEST}
        )
        self.start(config)
        self.assertEqual(self.request("GET", "/v2/jobs/" + UUID)[0], 200)
        self.assertNotIn("anzerai-bridge", self.core.requests[0]["headers"])

    def test_public_client_uses_bridge_key(self):
        self.core.reply = JOB
        client = Client(
            f"http://127.0.0.1:{self.port}",
            "header.payload.signature",
            allow_loopback_http=True,
            github=True,
            api_key=KEY,
        )
        self.assertEqual(client.status(UUID), JOB)
        headers = self.core.requests[0]["headers"]
        self.assertNotIn("anzerai-api-key", headers)
        self.assertEqual(headers["authorization"], "Bearer header.payload.signature")
        with self.assertRaises(ClientError):
            Client(
                f"http://127.0.0.1:{self.port}",
                "header.payload.signature",
                allow_loopback_http=True,
                github=True,
                api_key="short",
            )
        with self.assertRaises(ClientError):
            Client(
                f"http://127.0.0.1:{self.port}",
                "a" * 43,
                allow_loopback_http=True,
                api_key=KEY,
            )


if __name__ == "__main__":
    unittest.main()
