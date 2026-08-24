from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from config_finder import app


class ConfigFinderTests(unittest.TestCase):
    def test_atomic_write_and_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "data.json"
            app.atomic_write_text(target, '{"ok": true}\n')
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})
            self.assertEqual(
                app.sha256_file(target),
                hashlib.sha256(target.read_bytes()).hexdigest(),
            )

    def test_atomic_copy_preserves_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "source.bin"
            destination = Path(td) / "destination.bin"
            payload = b"\\x00\\x01config\\xff\\n"
            source.write_bytes(payload)
            app.atomic_copy(source, destination)
            self.assertEqual(destination.read_bytes(), payload)

    def test_jsonc_validation_preserves_string_content(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "settings.json"
            target.write_text(
                "{\n"
                "  // comment\n"
                '  "literal": "text,} and // comment-like text",\n'
                "  /* block comment */\n"
                '  "enabled": true,\n'
                "}\n",
                encoding="utf-8",
            )
            self.assertIsNone(app.validate_json(target))

    def test_registry_discovers_test_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "config.toml"
            source.write_text("[section]\nname = 'value'\n", encoding="utf-8")
            spec = app.ConfigSpec(
                key="test",
                name="Test config",
                category="Test",
                path_factory=lambda: source,
                description="Test configuration",
                source="unit-test",
            )
            registry = app.ConfigRegistry((spec,))
            infos = registry.discover(existing_only=True, include_digest=True)
            self.assertEqual(len(infos), 1)
            self.assertTrue(infos[0].exists)
            self.assertEqual(infos[0].sha256, app.sha256_file(source))

    def test_registry_alias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / ".sqliterc"
            source.write_text(".headers on\n", encoding="utf-8")
            spec = app.ConfigSpec(
                key="sqlite",
                name="SQLite",
                category="Database",
                path_factory=lambda: source,
                description="SQLite CLI config",
                source="unit-test",
            )
            registry = app.ConfigRegistry((spec,))
            self.assertEqual(registry.get("sqlite3").spec.key, "sqlite")

    def test_command_help_groups_exist(self) -> None:
        parser = app.build_parser()
        parsed = parser.parse_args(["--status", "--json"])
        self.assertTrue(parsed.status)
        self.assertTrue(parsed.json)

    def test_version_and_identity(self) -> None:
        self.assertEqual(app.__version__, "1.0.0")
        self.assertEqual(app.APP_AUTHOR, "Sina Alibabaei")
        self.assertEqual(app.APP_GITHUB, "https://github.com/sinaalibabaei")

    def test_snapshot_traversal_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            snapshot = root / "snapshot"
            snapshot.mkdir()
            payload = {
                "schema": "config-finder/backup-v2",
                "files": [{"key": "sqlite", "backup": "../evil", "source": str(root / "x")}],
            }
            (snapshot / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(app.restore_snapshot(snapshot, key="sqlite", force=True), app.EXIT_ERROR)


if __name__ == "__main__":
    unittest.main()
