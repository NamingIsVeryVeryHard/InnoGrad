import os
from pathlib import Path
import sys
import tempfile
import unittest

from dotenv import dotenv_values

from configure_pi import configure


class ConfigurePiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / ".env"
        self.path.write_text(
            "AI_MODE=chat\nAI_BASE_URL=https://example.invalid/v1\n"
            "AI_MODEL=local-test\nAI_API_KEY=test-only\nREVIEW_WORKFLOW=agent\n"
        )
        self.pi = Path(sys.executable)

    def test_migration_is_repeatable(self):
        configure(self.path, self.pi)
        first = self.path.read_bytes()
        configure(self.path, self.pi)
        self.assertEqual(first, self.path.read_bytes())
        config = dotenv_values(self.path)
        self.assertEqual(config["AI_MODE"], "pi")
        self.assertEqual(config["REVIEW_WORKFLOW"], "agent")
        self.assertEqual(config["MATERIAL_MODEL_API_KEY"], "test-only")
        self.assertEqual(config["MATERIAL_MODEL_NAME"], "local-test")
        self.assertEqual(config["MATERIAL_MODEL_BASE_URL"], config["AI_BASE_URL"])
        self.assertEqual(first.count(b"test-only"), 1)
        self.assertEqual(config["TEACHER_AGENT_MCP_URL"], "http://127.0.0.1:8000/api/v1/teacher-agent/mcp")
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_keeps_separate_settings(self):
        with self.path.open("a") as f:
            f.write(
                "MATERIAL_MODEL_NAME=other\nMATERIAL_MODEL_API_KEY=separate-test\n"
                "MATERIAL_MODEL_BASE_URL=https://materials.invalid/v1\n"
                "TEACHER_AGENT_MCP_URL=http://localhost:9000/mcp\n"
            )
        configure(self.path, self.pi)
        config = dotenv_values(self.path)
        self.assertEqual(config["MATERIAL_MODEL_NAME"], "other")
        self.assertEqual(config["MATERIAL_MODEL_API_KEY"], "separate-test")
        self.assertEqual(config["TEACHER_AGENT_MCP_URL"], "http://localhost:9000/mcp")

    def test_invalid_settings_leave_original_untouched(self):
        original = self.path.read_text()
        for value in (
            "AI_MODE=dsh", "AI_API_KEY=", "PI_API=anthropic-messages",
            "PI_BIN=/missing/pi", "MATERIAL_MODEL_NAME=partial",
        ):
            with self.subTest(value=value):
                self.path.write_text(original + value + "\n")
                before = self.path.read_bytes()
                with self.assertRaises(ValueError):
                    configure(self.path, self.pi)
                self.assertEqual(before, self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
