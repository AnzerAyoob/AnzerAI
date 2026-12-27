import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anzerai_client.api import ClientError
from anzerai_client.snapshot import (
    SNAPSHOT_FIELDS,
    build_snapshot,
    read_snapshot,
    write_snapshot,
)


class SnapshotBuilderTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.root / "notes.md").write_text("Notes\n", encoding="utf-8")
        (self.root / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
        (self.root / "key.pem").write_text("pem data\n", encoding="utf-8")
        (self.root / "secret.txt").write_text(
            "-----BEGIN RSA PRIVATE KEY-----\n", encoding="utf-8"
        )
        (self.root / "binary.bin").write_bytes(b"\xff\xfe\x00")
        (self.root / "empty.txt").write_text("", encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.root / "link.py").symlink_to(self.root / "src" / "app.py")
        self.revision = "a" * 40

    def build(self, **kwargs):
        return build_snapshot(
            self.root, "Example/Project", 100, 200, self.revision, **kwargs
        )

    def test_collects_bounded_text_files_and_skips_private_content(self):
        document = self.build()
        self.assertEqual(set(document), SNAPSHOT_FIELDS)
        self.assertEqual(document["repository"], "example/project")
        self.assertEqual((document["repository_id"], document["owner_id"]), (100, 200))
        self.assertEqual(document["revision"], self.revision)
        self.assertEqual(document["provenance"], "caller_supplied")
        paths = [item["path"] for item in document["files"]]
        self.assertEqual(paths, ["empty.txt", "notes.md", "src/app.py"])
        for item in document["files"]:
            self.assertEqual(set(item), {"path", "kind", "size", "text"})
            self.assertEqual(item["kind"], "file")
            self.assertEqual(item["size"], len(item["text"].encode("utf-8")))

    def test_limits_and_skip_are_respected(self):
        with patch("anzerai_client.snapshot.SNAPSHOT_FILES", 1):
            document = self.build()
        self.assertEqual([item["path"] for item in document["files"]], ["empty.txt"])
        document = self.build(skip=("empty.txt", "notes.md"))
        self.assertEqual([item["path"] for item in document["files"]], ["src/app.py"])
        (self.root / "large.txt").write_text("x" * 17000, encoding="utf-8")
        paths = [item["path"] for item in self.build()["files"]]
        self.assertNotIn("large.txt", paths)
        with patch("anzerai_client.snapshot.SNAPSHOT_TOTAL_BYTES", 10):
            self.assertEqual(
                [item["path"] for item in self.build()["files"]],
                ["empty.txt", "notes.md"],
            )

    def test_invalid_inputs_are_rejected(self):
        for args in (
            ("example/..", 100, 200, self.revision),
            ("bad", 100, 200, self.revision),
            ("example/project", 0, 200, self.revision),
            ("example/project", 100, 200, "A" * 40),
        ):
            with self.subTest(args=args), self.assertRaises(ClientError):
                build_snapshot(self.root, *args)
        with TemporaryDirectory(dir=Path.cwd()) as empty:
            with self.assertRaises(ClientError):
                build_snapshot(Path(empty), "example/project", 1, 2, self.revision)

    def test_snapshot_write_command(self):
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            with (
                patch(
                    "sys.argv",
                    [
                        "anzerai",
                        "snapshot-write",
                        "--repository",
                        "example/project",
                        "--repository-id",
                        "100",
                        "--owner-id",
                        "200",
                        "--revision",
                        self.revision,
                        "--output",
                        "snapshot.json",
                    ],
                ),
                patch("builtins.print") as output,
            ):
                from anzerai_client.__main__ import main

                self.assertEqual(main(), 0)
            self.assertEqual(
                json.loads(output.call_args.args[0]), {"files": 3, "bytes": 18}
            )
            document = read_snapshot("snapshot.json")
            self.assertEqual(
                [item["path"] for item in document["files"]],
                ["empty.txt", "notes.md", "src/app.py"],
            )
        finally:
            os.chdir(previous)

    def test_write_snapshot_round_trip_and_path_checks(self):
        document = self.build()
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            write_snapshot("snapshot.json", document)
            self.assertEqual(read_snapshot("snapshot.json"), document)
            for name in ("../outside.json", "secret.json", "sub/notes.txt", "x.jsonx"):
                with self.subTest(name=name), self.assertRaises(ClientError):
                    write_snapshot(name, document)
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
