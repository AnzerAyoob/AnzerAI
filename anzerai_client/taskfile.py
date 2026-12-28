"""Read a markdown task file and derive its result markdown path."""

import re
from pathlib import Path

from anzerai_client.api import ClientError
from anzerai_client.snapshot import PRIVATE_COMPONENTS

SEGMENT = re.compile(r"[A-Za-z0-9_.@+ -]{1,100}")
PRIVATE_WORDS = ("credential", "secret", "keyring", "service-account")
MAX_PATH = 240
MAX_TASK_BYTES = 1900
RESULT_SUFFIX = ".result.md"


def task_path(value: object) -> str:
    """Validate a repository-relative markdown path below the current workspace."""
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_PATH:
        raise ClientError("invalid task file path")
    parts = value.split("/")
    if (
        any(
            not SEGMENT.fullmatch(part)
            or part in {".", ".."}
            or part.strip() != part
            or part.endswith(".")
            for part in parts
        )
        or parts[0].lower() == ".github"
        or any(
            part.lower() in PRIVATE_COMPONENTS
            or part.lower().startswith(".env")
            or any(word in part.lower() for word in PRIVATE_WORDS)
            for part in parts
        )
        or not value.lower().endswith(".md")
    ):
        raise ClientError("invalid task file path")
    return value


def result_path(value: str) -> str:
    """Return the result markdown path next to a validated task file."""
    task = task_path(value)
    result = task[: -len(".md")] + RESULT_SUFFIX
    if len(result) > MAX_PATH:
        raise ClientError("invalid task file path")
    return task_path(result)


def _inside_workspace(name: str) -> Path:
    raw_path = Path(name)
    if (
        not raw_path.parts
        or raw_path.anchor
        or ".." in raw_path.parts
        or raw_path.suffix.lower() != ".md"
        or any(
            part.lower() in PRIVATE_COMPONENTS
            or part.lower().startswith(".env")
            or any(word in part.lower() for word in PRIVATE_WORDS)
            for part in raw_path.parts
        )
    ):
        raise ValueError
    root = Path.cwd().resolve()
    file = root
    for part in raw_path.parts:
        file /= part
        if file.is_symlink() or file.is_junction():
            raise ValueError
    return file


def read_task_markdown(name: str) -> tuple[str, str]:
    """Return the validated task file path and its prompt text."""
    path = task_path(name)
    try:
        file = _inside_workspace(path)
        resolved = file.resolve(strict=True)
        if not resolved.is_relative_to(Path.cwd().resolve()) or not resolved.is_file():
            raise ValueError
        data = resolved.read_bytes()
    except (OSError, ValueError):
        raise ClientError("invalid task file within the current workspace") from None
    if not 1 <= len(data) <= MAX_TASK_BYTES:
        raise ClientError("task file must be 1 to 1900 bytes")
    try:
        text = data.decode("utf-8").strip()
    except UnicodeError:
        raise ClientError("task file must be UTF-8 text") from None
    if not text or "\x00" in text:
        raise ClientError("task file must contain a text prompt")
    return path, text


def write_task_copy(name: str, text: str) -> None:
    """Write the validated prompt to a .txt file below the current workspace."""
    try:
        raw_path = Path(name)
        if (
            not raw_path.parts
            or raw_path.anchor
            or ".." in raw_path.parts
            or raw_path.suffix.lower() != ".txt"
            or any(
                part.lower() in PRIVATE_COMPONENTS
                or part.lower().startswith(".env")
                or any(word in part.lower() for word in PRIVATE_WORDS)
                for part in raw_path.parts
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
        resolved.write_text(text, encoding="utf-8")
    except (OSError, ValueError):
        raise ClientError(
            "invalid task copy path within the current workspace"
        ) from None
