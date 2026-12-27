"""Load the caller's explicit snapshot document without traversing its file entries."""

import json
import os
import re
import stat
from pathlib import Path

from anzerai_client.api import REPOSITORY, ClientError

MAX_BYTES = 3_500_000
SNAPSHOT_FILES = 120
SNAPSHOT_FILE_BYTES = 16384
SNAPSHOT_TOTAL_BYTES = 196608
REVISION = re.compile(r"[a-f0-9]{40}")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|(?:gh[pousr]_|github_pat_|sk-or-v1-|AKIA|AIza)[A-Za-z0-9_-]{12,}"
)
PRIVATE_COMPONENTS = {
    ".git",
    ".ssh",
    ".aws",
    ".azure",
    ".gnupg",
    "secrets",
    "credentials",
}
SNAPSHOT_DIRS = PRIVATE_COMPONENTS | {
    ".venv",
    "node_modules",
    "vendor",
    "__pycache__",
    ".terraform",
    ".kube",
    "dumps",
}
PRIVATE_NAMES = {
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "service-account.json",
    "keyring.json",
    "secrets.json",
}
PRIVATE_SUFFIXES = (
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".jks",
    ".kdbx",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".dump",
    ".bak",
)
SNAPSHOT_FIELDS = {
    "version",
    "repository",
    "repository_id",
    "owner_id",
    "revision",
    "provenance",
    "files",
}
FIELDS = SNAPSHOT_FIELDS


def unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError
        result[name] = value
    return result


def _snapshot_excluded(name: str) -> bool:
    lower = name.lower()
    return (
        lower.startswith(".env")
        or lower in PRIVATE_NAMES
        or any(word in lower for word in ("credential", "secret", "keyring"))
        or lower.endswith(PRIVATE_SUFFIXES)
    )


def build_snapshot(
    root: Path,
    repository: str,
    repository_id: int,
    owner_id: int,
    revision: str,
    *,
    skip: tuple[str, ...] = (),
) -> dict:
    """Collect bounded text files from the checked-out repository."""
    if (
        not isinstance(repository, str)
        or not REPOSITORY.fullmatch(repository)
        or repository.split("/")[1] in {".", ".."}
    ):
        raise ClientError("invalid snapshot repository")
    if any(type(value) is not int or value < 1 for value in (repository_id, owner_id)):
        raise ClientError("invalid snapshot repository identifiers")
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ClientError("invalid snapshot revision")
    base = Path(root).resolve()
    skipped = {Path(name).as_posix() for name in skip}
    files = []
    total = 0
    for directory, subdirectories, names in os.walk(base, followlinks=False):
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if name.lower() not in SNAPSHOT_DIRS
            and not name.lower().startswith(".env")
            and not (Path(directory) / name).is_symlink()
        )
        for name in sorted(names):
            if len(files) >= SNAPSHOT_FILES:
                break
            path = Path(directory) / name
            relative = path.relative_to(base).as_posix()
            if (
                relative in skipped
                or _snapshot_excluded(name)
                or path.is_symlink()
                or not path.is_file()
            ):
                continue
            size = path.stat().st_size
            if size > SNAPSHOT_FILE_BYTES or total + size > SNAPSHOT_TOTAL_BYTES:
                continue
            try:
                data = path.read_bytes()
                text = data.decode("utf-8")
            except (OSError, UnicodeError):
                continue
            if CONTROL.search(text) or SECRET_TEXT.search(text):
                continue
            files.append({"path": relative, "kind": "file", "size": size, "text": text})
            total += size
    if not files:
        raise ClientError("no eligible text files for the snapshot")
    return {
        "version": 1,
        "repository": repository.lower(),
        "repository_id": repository_id,
        "owner_id": owner_id,
        "revision": revision,
        "provenance": "caller_supplied",
        "files": files,
    }


def write_snapshot(name: str, document: dict) -> None:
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
        data = json.dumps(document, ensure_ascii=True, separators=(",", ":"))
        if len(data.encode("utf-8")) > MAX_BYTES:
            raise ValueError
        resolved.write_text(data, encoding="utf-8")
    except (OSError, ValueError, TypeError, RecursionError):
        raise ClientError(
            "invalid snapshot output path within the current workspace"
        ) from None


def read_snapshot(name: str) -> dict:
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
        expected = resolved.stat()
        if not stat.S_ISREG(expected.st_mode):
            raise ValueError
        with resolved.open("rb") as stream:
            if not os.path.samestat(expected, os.fstat(stream.fileno())):
                raise ValueError
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError
        snapshot = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        if (
            not isinstance(snapshot, dict)
            or snapshot.keys() != FIELDS
            or type(snapshot["version"]) is not int
            or snapshot["version"] != 1
            or not isinstance(snapshot["files"], list)
        ):
            raise ValueError
        return snapshot
    except (OSError, ValueError, RecursionError):
        raise ClientError(
            "invalid snapshot document within the current workspace"
        ) from None
