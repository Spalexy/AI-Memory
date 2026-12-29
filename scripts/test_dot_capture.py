# SPDX-FileCopyrightText: 2026 Aleksandr Pridacha (Spalexy)
# SPDX-License-Identifier: MIT
# License text: LICENSES/MIT.txt

"""Локальные проверки на вымышленном разговоре во временной папке."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class CaptureTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inbox = self.root / "03_ВХОДЯЩИЕ"
        for folder in (self.inbox, self.root / "scripts", self.root / "02_БАЗА_ИИ"):
            folder.mkdir()
        (self.root / "AGENTS.md").write_text("Тест")
        for name in ("dot_capture", "dot_gemini", "sync_vault", "nightly_maintenance"):
            shutil.copy(Path(__file__).with_name(name + ".py"), self.root / "scripts")
        self.note = dict(project="Маяк", kind="идея", text="Аудиогид обсуждается. Решения нет.")

    def call(self, *args, code=0, script="dot_capture"):
        result = subprocess.run([sys.executable, "-B", f"scripts/{script}.py", *args],
                                cwd=self.root, text=True, capture_output=True,
                                input=json.dumps(self.note))
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def test_preview_local(self):
        preview = self.call()
        self.assertFalse(list(self.root.rglob("*Dot_*.md")))
        p = self.root / json.loads(self.call("--approved", "local"))["path"]
        self.assertEqual(p.read_text(), preview)
        status = json.loads(self.call("status", script="dot_gemini"))
        self.assertEqual(status["queue"], [])
        self.assertEqual(status["entries"], [])
        self.assertEqual(json.loads(self.call("--approved", "gemini"))["state"], "duplicate")

    def test_queue_archive(self):
        saved = json.loads(self.call("--approved", "gemini"))
        p = self.root / saved["path"]
        self.assertEqual(p.parent, self.inbox)
        self.assertEqual(saved["route"], "gemini")
        self.assertEqual(saved["sha256"], hashlib.sha256(p.read_bytes()).hexdigest())
        self.assertEqual(json.loads(self.call("status", script="dot_gemini"))["queue"], [p.name])
        (self.inbox / "_архив").mkdir()
        p.rename(self.inbox / "_архив" / p.name)
        self.assertEqual(json.loads(self.call("--approved", "gemini"))["state"], "duplicate")

    def test_agent_sources(self):
        for source, name in (("codex", "Codex"), ("claude", "Claude Code"), ("antigravity", "Antigravity")):
            self.note["project"] = "Маяк " + name
            preview = self.call("--source", source)
            self.assertIn("разговор с " + name + ",", preview)
            saved = json.loads(self.call("--source", source, "--approved", "gemini"))
            path = self.root / saved["path"]
            self.assertEqual(path.read_text(), preview)
            self.assertEqual(path.parent, self.inbox)
            self.assertEqual(json.loads(self.call("--approved", "local"))["state"], "duplicate")
        self.assertEqual(len(list(self.inbox.glob("*.md"))), 3)
        self.call("--source", "other", code=2)

    def test_codex_preview_then_local(self):
        preview = self.call("--source", "codex")
        self.assertEqual(list(self.root.rglob("*.md")), [self.root / "AGENTS.md"])
        saved = json.loads(self.call("--source", "codex", "--approved", "local"))
        path = self.root / saved["path"]
        self.assertEqual(path.parent, self.root / "04_ЛОКАЛЬНО")
        self.assertEqual(path.read_text(), preview)
        self.assertIn("_Codex_", path.name)
        self.assertFalse(list(self.inbox.iterdir()))
        self.assertEqual(json.loads(self.call("--source", "claude", "--approved", "gemini"))["state"],
                         "duplicate")

    def test_agent_local(self):
        first = self.call("--source", "claude", "--approved", "local")
        self.assertIn("04_ЛОКАЛЬНО", json.loads(first)["path"])
        second = self.call("--source", "antigravity", "--approved", "gemini")
        self.assertEqual(json.loads(second)["state"], "duplicate")
        self.assertFalse(list(self.inbox.iterdir()))

    def test_reject(self):
        self.note["text"] = "password=example-only"
        self.call("--approved", "local", code=2)
        self.note.update(kind="предпочтение", text="Люблю краткие ответы.")
        self.call("--approved", "gemini", code=2)
        self.assertFalse(list(self.root.rglob("*Dot_*.md")))


if __name__ == "__main__":
    unittest.main()
