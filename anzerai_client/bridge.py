"""Public gateway that forwards accepted requests to a private Core service."""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from anzerai_client.api import API_KEY, REPOSITORY

TOKEN = re.compile(r"[a-zA-Z0-9_-]{43,128}")
DIGEST = re.compile(r"[a-f0-9]{64}")
UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
GET_PATH = re.compile(
    rf"/(?:v2/jobs|v3/jobs|v4/inference|v5/analysis|v6/execution)/{UUID}"
)
CANCEL_PATH = re.compile(
    rf"/(?:v3/jobs|v4/inference|v5/analysis|v6/execution)/{UUID}/cancel"
)
POST_PATHS = {
    "/v2/jobs",
    "/v3/jobs",
    "/v4/inference",
    "/v5/analysis",
    "/v6/execution",
    "/v7/repair",
}
PROVIDER_PATHS = {"/v4/inference", "/v5/analysis", "/v6/execution", "/v7/repair"}
API_KEY_HEADER = "AnzerAI-API-Key"
BRIDGE_HEADER = "AnzerAI-Bridge"
PROVIDER_KEY_HEADER = "AnzerAI-Provider-Key"
MAX_RESPONSE_BYTES = 1048576
MAX_BODY_BYTES = 4 * 1048576
DEFAULT_BODY_BYTES = 2 * 1048576
DEFAULT_RATE_LIMIT = 120
DEFAULT_RATE_WINDOW = 60
LENGTH = re.compile(r"[0-9]{1,10}")
BRIDGE = logging.getLogger("anzerai.bridge")


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def read_keys(raw: str) -> dict[str, str]:
    try:
        entries = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(entries, dict) or not entries:
            raise ValueError
        keys: dict[str, str] = {}
        for name, digest in entries.items():
            if (
                not isinstance(name, str)
                or not REPOSITORY.fullmatch(name)
                or name.split("/")[1] in {".", ".."}
                or name.lower() in keys
                or not isinstance(digest, str)
                or not DIGEST.fullmatch(digest)
                or digest in keys.values()
            ):
                raise ValueError
            keys[name.lower()] = digest
        return keys
    except (ValueError, RecursionError):
        raise ValueError(
            "ANZERAI_BRIDGE_KEYS must map repositories to distinct SHA-256 digests"
        ) from None


class RateLimiter:
    """Fixed-window request counter for each authenticated repository key."""

    def __init__(self, limit: int, window: int, clock=monotonic):
        self.limit = limit
        self.window = window
        self.clock = clock
        self.lock = Lock()
        self.buckets: dict[str, tuple[float, int]] = {}

    def check(self, key: str) -> tuple[bool, int]:
        now = self.clock()
        with self.lock:
            start, count = self.buckets.get(key, (now, 0))
            if now - start >= self.window:
                start, count = now, 0
            if count >= self.limit:
                return False, max(1, int(self.window - (now - start) + 0.999))
            self.buckets[key] = (start, count + 1)
            return True, 0


@dataclass(frozen=True)
class BridgeConfig:
    core_scheme: str
    core_host: str
    core_port: int | None
    keys: dict[str, str]
    token: str | None = None
    max_bytes: int = DEFAULT_BODY_BYTES
    rate_limit: int = DEFAULT_RATE_LIMIT
    rate_window: int = DEFAULT_RATE_WINDOW

    @classmethod
    def from_environment(cls, env: dict[str, str]) -> "BridgeConfig":
        raw = env.get("ANZERAI_CORE_URL", "")
        try:
            url = urlsplit(raw)
            port = url.port
            if (
                not url.hostname
                or port == 0
                or url.netloc.endswith(":")
                or url.netloc != url.netloc.strip()
                or any(char.isspace() or ord(char) < 32 for char in raw)
                or url.username is not None
                or "\\" in raw
                or url.path not in ("", "/")
                or "?" in raw
                or "#" in raw
            ):
                raise ValueError
        except ValueError:
            raise ValueError(
                "ANZERAI_CORE_URL must be an HTTPS origin or loopback address"
            ) from None
        try:
            loopback = ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = False
        if url.scheme == "http":
            if not loopback:
                raise ValueError(
                    "ANZERAI_CORE_URL must be an HTTPS origin or loopback address"
                )
        elif url.scheme != "https":
            raise ValueError(
                "ANZERAI_CORE_URL must be an HTTPS origin or loopback address"
            )
        keys = read_keys(env.get("ANZERAI_BRIDGE_KEYS", ""))
        token = env.get("ANZERAI_BRIDGE_TOKEN")
        if token is not None and not TOKEN.fullmatch(token):
            raise ValueError("ANZERAI_BRIDGE_TOKEN must be 43-128 URL-safe characters")
        raw_bytes = env.get("ANZERAI_BRIDGE_MAX_BYTES")
        if raw_bytes is None:
            max_bytes = DEFAULT_BODY_BYTES
        elif LENGTH.fullmatch(raw_bytes) and 1024 <= int(raw_bytes) <= MAX_BODY_BYTES:
            max_bytes = int(raw_bytes)
        else:
            raise ValueError("ANZERAI_BRIDGE_MAX_BYTES must be 1024 to 4194304")
        raw_limit = env.get("ANZERAI_BRIDGE_RATE_LIMIT")
        if raw_limit is None:
            rate_limit = DEFAULT_RATE_LIMIT
        elif LENGTH.fullmatch(raw_limit) and 1 <= int(raw_limit) <= 100000:
            rate_limit = int(raw_limit)
        else:
            raise ValueError("ANZERAI_BRIDGE_RATE_LIMIT must be 1 to 100000")
        raw_window = env.get("ANZERAI_BRIDGE_RATE_WINDOW")
        if raw_window is None:
            rate_window = DEFAULT_RATE_WINDOW
        elif LENGTH.fullmatch(raw_window) and 1 <= int(raw_window) <= 3600:
            rate_window = int(raw_window)
        else:
            raise ValueError("ANZERAI_BRIDGE_RATE_WINDOW must be 1 to 3600 seconds")
        return cls(
            url.scheme,
            url.hostname,
            port or (443 if url.scheme == "https" else 80),
            keys,
            token,
            max_bytes,
            rate_limit,
            rate_window,
        )


def create_server(config: BridgeConfig, port: int) -> ThreadingHTTPServer:
    limiter = RateLimiter(config.rate_limit, config.rate_window)

    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def log_message(self, format: str, *args: object) -> None:
            pass

        def send_error(self, code: int, message=None, explain=None) -> None:
            self.respond(code, {"error": "invalid_http_request"})

        def respond(
            self, code: int, body: dict | bytes, *, headers: dict | None = None
        ) -> None:
            payload = (
                body
                if isinstance(body, bytes)
                else json.dumps(body, separators=(",", ":")).encode("utf-8")
            )
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def header(self, name: str) -> str:
            values = self.headers.get_all(name, [])
            return values[0] if len(values) == 1 else ""

        def authenticate(self) -> str | None:
            values = self.headers.get_all(API_KEY_HEADER, [])
            if len(values) != 1 or not API_KEY.fullmatch(values[0]):
                return None
            candidate = hashlib.sha256(values[0].encode("ascii")).hexdigest()
            for repository, digest in config.keys.items():
                if hmac.compare_digest(candidate, digest):
                    return repository
            return None

        def denied(self) -> None:
            BRIDGE.warning("event=bridge_denied stage=authentication")
            self.respond(401, {"error": "unauthorized"})

        def within_rate(self, repository: str) -> bool:
            allowed, retry_after = limiter.check(repository)
            if not allowed:
                BRIDGE.warning(
                    "event=bridge_denied stage=rate_limit repository=%s", repository
                )
                self.respond(
                    429,
                    {"error": "rate_limited"},
                    headers={"Retry-After": str(retry_after)},
                )
            return allowed

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self.respond(200, {"status": "ok"})
                return
            repository = self.authenticate()
            if repository is None:
                self.denied()
                return
            if not self.within_rate(repository):
                return
            if not GET_PATH.fullmatch(self.path):
                self.respond(404, {"error": "not_found"})
                return
            length = self.header("Content-Length")
            if length not in ("", "0") or self.headers.get_all("Transfer-Encoding"):
                self.respond(400, {"error": "invalid_request"})
                return
            self.forward(repository, "GET", self.path, b"", None)

        def do_POST(self) -> None:
            repository = self.authenticate()
            if repository is None:
                self.denied()
                return
            if not self.within_rate(repository):
                return
            if CANCEL_PATH.fullmatch(self.path):
                length = self.header("Content-Length")
                if length not in ("", "0") or self.headers.get_all("Transfer-Encoding"):
                    self.respond(400, {"error": "invalid_request"})
                    return
                self.forward(repository, "POST", self.path, b"", None)
                return
            if self.path not in POST_PATHS:
                self.respond(404, {"error": "not_found"})
                return
            body = self.read_body()
            if body is None:
                return
            self.forward(
                repository,
                "POST",
                self.path,
                body,
                self.header("Content-Type") or None,
            )

        def read_body(self) -> bytes | None:
            if self.headers.get_all("Transfer-Encoding"):
                self.respond(400, {"error": "invalid_request"})
                return None
            length = self.header("Content-Length")
            if not LENGTH.fullmatch(length):
                self.respond(400, {"error": "invalid_request"})
                return None
            size = int(length)
            if size > config.max_bytes:
                BRIDGE.warning("event=bridge_denied stage=body_size")
                self.respond(413, {"error": "request_too_large"})
                return None
            payload = self.rfile.read(size)
            if len(payload) != size:
                self.respond(400, {"error": "invalid_request"})
                return None
            return payload

        def forward(
            self,
            repository: str,
            method: str,
            path: str,
            body: bytes,
            content_type: str | None,
        ) -> None:
            upstream: dict[str, str] = {}
            allowed = ["Authorization"]
            if method == "POST" and path in PROVIDER_PATHS:
                allowed.append(PROVIDER_KEY_HEADER)
            elif self.headers.get_all(PROVIDER_KEY_HEADER):
                self.respond(400, {"error": "invalid_credential"})
                return
            for name in allowed:
                values = self.headers.get_all(name, [])
                if len(values) > 1 or (
                    values and (not values[0] or "\r" in values[0] or "\n" in values[0])
                ):
                    self.respond(400, {"error": "invalid_request"})
                    return
                if values:
                    upstream[name] = values[0]
            if content_type is not None:
                if "\r" in content_type or "\n" in content_type:
                    self.respond(400, {"error": "invalid_request"})
                    return
                upstream["Content-Type"] = content_type
            if config.token is not None:
                upstream[BRIDGE_HEADER] = config.token
            upstream["Connection"] = "close"
            connection_type = (
                HTTPSConnection if config.core_scheme == "https" else HTTPConnection
            )
            try:
                connection = connection_type(
                    config.core_host, config.core_port, timeout=30
                )
                try:
                    connection.request(
                        method,
                        path,
                        body=body if method == "POST" else None,
                        headers=upstream,
                    )
                    response = connection.getresponse()
                    status = response.status
                    data = response.read(MAX_RESPONSE_BYTES + 1)
                finally:
                    connection.close()
            except (OSError, HTTPException):
                BRIDGE.warning("event=upstream_unavailable repository=%s", repository)
                self.respond(502, {"error": "upstream_unavailable"})
                return
            if len(data) > MAX_RESPONSE_BYTES:
                BRIDGE.warning("event=upstream_invalid repository=%s", repository)
                self.respond(502, {"error": "upstream_invalid"})
                return
            try:
                json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeError, RecursionError):
                BRIDGE.warning("event=upstream_invalid repository=%s", repository)
                self.respond(502, {"error": "upstream_invalid"})
                return
            BRIDGE.info(
                "event=forward repository=%s method=%s status=%d",
                repository,
                method,
                status,
            )
            self.respond(status, data)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    try:
        config = BridgeConfig.from_environment(dict(os.environ))
        raw = os.environ.get("ANZERAI_BRIDGE_PORT", "8787")
        if not LENGTH.fullmatch(raw) or int(raw) > 65535:
            raise ValueError("ANZERAI_BRIDGE_PORT must be a port number")
        port = int(raw)
    except ValueError as error:
        print(f"anzerai-bridge: {error}", file=sys.stderr)
        return 2
    server = create_server(config, port)
    print(
        f"anzerai-bridge: listening on 127.0.0.1:{server.server_port}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
