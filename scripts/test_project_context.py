# SPDX-FileCopyrightText: 2026 Aleksandr Pridacha (Spalexy)
# SPDX-License-Identifier: MIT
# License text: LICENSES/MIT.txt

"""Offline tests for all three SessionStart integrations and the approved capture pipeline."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class ProjectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / "vault"
        self.scripts = self.vault / "scripts"
        self.project = self.root / "first" / "Demo"
        self.other = self.root / "second" / "Demo"
        self.cards = self.vault / "02_БАЗА_ИИ" / "Проекты"
        for folder in (self.project / ".git", self.other / ".git", self.project / "src",
                       self.scripts, self.cards, self.vault / "03_ВХОДЯЩИЕ"):
            folder.mkdir(parents=True)
        (self.vault / "AGENTS.md").write_text("test")
        for name in ("project_context", "nightly_maintenance", "dot_capture", "dot_gemini", "sync_vault"):
            shutil.copy(Path(__file__).with_name(name + ".py"), self.scripts)
        self.run_cli("sync_vault", "--init")
        self.card = self.cards / "Маяк.md"

    def run_cli(self, script, *args, cwd=None, data=None, fail=False):
        out = subprocess.run([sys.executable, "-B", str(self.scripts / (script + ".py")), *args],
                             cwd=cwd or self.project, text=True, capture_output=True,
                             input=json.dumps(data))
        self.assertEqual(out.returncode != 0, fail, out.stdout + out.stderr)
        return out.stdout

    def hook(self, agent, folder=None):
        key = "hook_event_name" if agent == "codex" else "hookEventName"
        event = {"cwd": str(folder or self.project), key: "SessionStart", "source": "startup"}
        return json.loads(self.run_cli("project_context", "--hook", agent, data=event))

    def test_boundaries(self):
        self.card.write_text("# Маяк\n## Решения\n- Согласовано\n- устарело: старое\n"
                             "## Идеи\n- Частное\n")
        self.assertEqual(self.hook("claude"), {})
        self.run_cli("project_context", "--bind", "Маяк")
        self.run_cli("project_context", "--bind", "Маяк", cwd=self.other, fail=True)
        self.assertEqual(self.hook("antigravity", self.other), {})
        out = self.hook("claude", self.project / "src")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Согласовано", out)
        self.assertNotIn("старое", out)
        self.assertNotIn("Частное", out)
        self.card.rename(self.vault / "private.md")
        self.card.symlink_to(self.vault / "private.md")
        self.assertEqual(self.hook("claude"), {})

    def test_codex_resume(self):
        self.card.write_text("# Маяк\n## Решения\n- Используем май.\n## Идеи\n- Приватное\n")
        self.run_cli("project_context", "--bind", "Маяк")
        event = dict(cwd=str(self.project / "src"), hook_event_name="SessionStart", source="resume")
        response = json.loads(self.run_cli("project_context", "--hook", "codex", data=event))
        payload = response["hookSpecificOutput"]
        self.assertEqual(payload["hookEventName"], "SessionStart")
        self.assertIn("Используем май", payload["additionalContext"])
        self.assertNotIn("Приватное", payload["additionalContext"])
        event["hook_event_name"] = "Stop"
        self.assertEqual(json.loads(self.run_cli("project_context", "--hook", "codex", data=event)), {})

    def test_query(self):
        uid = "0123456789abcdef01234567"
        rows = [
            "Индексация включена у фонового задания.",
            "Способ доставки согласован.",
            "Утверждена сетка.",
            "Выбран шрифт.",
            "Выбран размер изображения.",
            "Выбран цвет.",
            "Архивная индексация использует SQLite backups.",
        ]
        self.card.write_text("## Решения\n" + "".join(f"- {row}\n" for row in rows)
                             + f"## Исправления\n- актуально · {uid}:v1 · Прежний формат Raronly\n"
                             + f"- актуально · {uid}:v2 · Новый формат Ziponly\n"
                             + "- отменено: TabooCancel\n- password: TabooPrivate\n"
                             + "## Идеи\n- TabooIdea\n")
        (self.cards / "Другой.md").write_text("## Решения\n- TabooForeign\n")
        local = self.vault / "04_ЛОКАЛЬНО"
        local.mkdir()
        (local / "private.md").write_text("## Решения\n- TabooLocal\n")
        self.run_cli("project_context", "--bind", "Маяк")
        self.run_cli("project_context", "--bind", "Другой", cwd=self.other)
        snapshot = {file: file.read_bytes() for file in self.vault.rglob("*") if file.is_file()}

        def search(query, *options, cwd=None):
            return json.loads(self.run_cli("project_context", "--query=" + query, *options, cwd=cwd))

        start = json.loads(self.run_cli("project_context"))
        self.assertEqual(len(start["decisions"]), 6)
        self.assertNotIn(rows[6], str(start))
        for agent in ("codex", "claude", "antigravity"):
            response = self.hook(agent)
            if agent == "antigravity":
                context = response["injectSteps"][0]["systemMessage"]["systemMessage"]
            else:
                context = response["hookSpecificOutput"]["additionalContext"]
            self.assertIn("--query=", context)
            self.assertNotIn(rows[6], context)

        result = search("Как включается ИНДЕКСАЦИИ, sqlite BACKUP?", "--max-results", "1",
                        cwd=self.project / "src")
        self.assertEqual(result["card"], self.card.name)
        self.assertEqual(len(result["decisions"]), 1)
        self.assertEqual(result["decisions"][0]["text"], rows[6])
        self.assertRegex(result["decisions"][0]["id"], r"^[a-f0-9]{24}:v1$")
        self.assertEqual(search("Ziponly")["decisions"][0]["id"], f"{uid}:v2")
        for term in ("Raronly", "TabooForeign", "TabooLocal", "TabooIdea",
                     "TabooPrivate", "TabooCancel", "nonexistent"):
            self.assertEqual(search(term), {"status": "no_match", "decisions": []})
        self.assertEqual(search("Ziponly", cwd=self.other)["status"], "no_match")
        self.assertEqual(search("  Как и что?!  ")["status"], "empty_query")
        ambiguous = search("индексация индексации")
        self.assertEqual([item["text"] for item in ambiguous["decisions"]], [rows[0], rows[6]])
        result = search("индексация")
        first = self.run_cli("project_context", "--query=индексация", "--max-results", "1")
        budget = len(first.encode("utf-8"))
        limited = self.run_cli("project_context", "--query=индексация", "--max-bytes", str(budget))
        self.assertEqual(len(limited.encode("utf-8")), budget)
        self.assertEqual(len(result["decisions"]), 2)
        tiny = self.run_cli("project_context", "--query=индексация", "--max-bytes", "64")
        self.assertLessEqual(len(tiny.encode("utf-8")), 64)
        self.assertEqual(json.loads(tiny)["status"], "budget")
        self.run_cli("project_context", "--query=Ziponly", "--bind", "Другой", fail=True)
        self.run_cli("project_context", "--query=Ziponly", "--max-bytes", "63", fail=True)
        self.run_cli("project_context", "--query=" + "я" * 2049, fail=True)
        self.assertEqual(snapshot, {file: file.read_bytes() for file in self.vault.rglob("*")
                                    if file.is_file()})

    def draft(self, agent, kind, text, project="Маяк"):
        data = dict(project=project, kind=kind, text=text)
        saved = json.loads(self.run_cli("dot_capture", "--approved", "gemini", "--source", agent,
                                        "--workspace", str(self.project), data=data))
        note = self.vault / saved["path"]
        # Only the model boundary is stubbed, in the disposable copy.
        (self.scripts / "offline_preview.py").write_text(
            "import dot_gemini as dot\n"
            "from unittest.mock import patch\n"
            "with patch.object(dot, 'generate', return_value=" + repr(dict(
                title="Сроки выставки", summary=text, facts=[], lessons=[], ideas=[],
                about_me=[], questions=[], topics=[], projects=[dict(name=project, note=text)]))
            + "):\n    dot.main()\n")
        queued = json.loads(self.run_cli("dot_gemini", "status"))
        row = next(r for r in queued["entries"] if r["file"] == note.name)
        self.assertEqual(row["state"], "pending")
        fingerprint = hashlib.sha256(note.read_bytes()).hexdigest()
        return self.run_cli("offline_preview", "preview", "--allow-google", "--sha256", fingerprint,
                            "--", note.name).split()[-1]

    def propose(self, key, target, fail=False):
        out = self.run_cli("dot_gemini", "propose", key, "--replace", target,
                           "--reason", "Ремонт", fail=fail)
        if not fail:
            self.assertIn(target, out)
            self.assertIn("Открытие в мае", out)
            self.assertIn("Открытие в июне", out)
            return out.split()[-1]

    def current(self):
        return json.loads(self.run_cli("project_context"))["decisions"][0].split()[0]

    def test_handoff(self):
        first = self.draft("codex", "решение", "Открытие в мае.")
        self.run_cli("dot_gemini", "apply", "--approve-write", first)
        ref = self.current()
        self.assertTrue(ref.endswith(":v1"))
        key = self.draft("claude", "исправление", "Открытие в июне.")
        before = self.card.read_bytes()
        self.propose(key, "missing:v1", fail=True)
        self.run_cli("dot_gemini", "apply", "--approve-write", key, fail=True)
        proposal = self.propose(key, ref)
        self.run_cli("dot_gemini", "apply", "--approve-write", proposal, fail=True)
        self.run_cli("dot_gemini", "apply", "--approve-write", proposal, "--confirm-replace", "wrong", fail=True)
        self.assertEqual(before, self.card.read_bytes())
        self.assertNotIn("июне", str(self.hook("codex")))
        self.run_cli("dot_gemini", "apply", "--approve-write", proposal, "--confirm-replace", ref)
        history = self.card.read_text()
        self.assertIn("устарело · " + ref + " · ", history)
        self.assertIn("Codex · решение — Открытие в мае.", history)
        self.assertIn("Заменяет " + ref + ". Причина — Ремонт", history)
        self.assertEqual(self.current(), ref[:-1] + "2")
        self.run_cli("dot_gemini", "apply", "--approve-write", proposal, "--confirm-replace", ref, fail=True)
        self.assertEqual(history, self.card.read_text())
        for source, kind, text in (("antigravity", "решение", "Вход по билетам."),
                                   ("codex", "идея", "Запустить буфет.")):
            self.run_cli("dot_gemini", "apply", "--approve-write", self.draft(source, kind, text))
        self.run_cli("dot_capture", "--approved", "local",
                     data=dict(project="Маяк", kind="решение", text="Только локально."))
        for agent in ("claude", "antigravity", "codex"):
            message = str(self.hook(agent))
            self.assertIn("Claude Code · исправление — Открытие в июне.", message)
            self.assertIn("Antigravity · решение — Вход по билетам.", message)
            for hidden in ("в мае", ref, "буфет", "Только локально", "03_ВХОДЯЩИЕ"):
                self.assertNotIn(hidden, message)
            self.assertEqual(self.hook(agent, self.other), {})

    def test_legacy_and_conflicts(self):
        self.run_cli("project_context", "--bind", "Маяк")
        legacy = "# Маяк\n## Исправления\n- Открытие в мае.\n"
        self.card.write_text(legacy)
        ref = self.current()
        key = self.draft("claude", "исправление", "Открытие в июне.")
        proposal = self.propose(key, ref)
        self.card.write_text(legacy + "- Другое решение\n")
        self.run_cli("dot_gemini", "apply", "--approve-write", proposal, "--confirm-replace", ref, fail=True)
        self.card.write_text(legacy + "- Открытие в мае.\n")
        self.propose(key, ref, fail=True)
        self.card.write_text(legacy.replace("в мае", "в апреле"))
        (self.cards / "Другой.md").write_text(legacy)
        self.propose(key, ref, fail=True)
        self.card.write_text(legacy)
        self.run_cli("dot_gemini", "apply", "--approve-write", proposal, "--confirm-replace", ref)
        self.assertNotIn("в мае", str(self.hook("claude")))
        self.assertIn("устарело · " + ref, self.card.read_text())
        next_key = self.draft("codex", "исправление", "Открытие в июле.")
        self.propose(next_key, ref, fail=True)
        current = self.current()
        out = self.run_cli("dot_gemini", "propose", next_key, "--replace", current,
                           "--reason", "Продление ремонта")
        self.run_cli("dot_gemini", "apply", "--approve-write", out.split()[-1], "--confirm-replace", current)
        self.assertEqual(self.current(), ref[:-1] + "3")
        self.assertIn("июле", str(self.hook("codex")))
        self.assertNotIn("июне", str(self.hook("codex")))
        self.assertEqual(self.card.read_text().count("- устарело · "), 2)

    def test_foreign_target(self):
        first = self.draft("codex", "решение", "Открытие в мае.")
        self.run_cli("dot_gemini", "apply", "--approve-write", first)
        ref = self.current()
        before = self.card.read_bytes()
        self.project = self.other
        key = self.draft("claude", "исправление", "Открытие в июне.", project="Другой")
        self.propose(key, ref, fail=True)
        self.assertEqual(before, self.card.read_bytes())
        self.assertFalse((self.cards / "Другой.md").exists())


if __name__ == "__main__":
    unittest.main()
