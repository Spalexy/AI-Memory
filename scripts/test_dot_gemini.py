# SPDX-FileCopyrightText: 2026 Aleksandr Pridacha (Spalexy)
# SPDX-License-Identifier: MIT
# License text: LICENSES/MIT.txt

"""Offline integration checks. --live adds one synthetic Gemini request."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
NOTE = ("Выставка проекта «Лунный сад». Срок 2031-03-10 устарел. "
        "Утвердили открытие 2031-03-17 из-за ремонта. "
        "Идея без решения — аудиогид. Урок — проверять проектор заранее.")


def test(live):
    with tempfile.TemporaryDirectory(prefix="dot-wiki-") as tmp:
        root = Path(tmp).resolve()
        scripts = root / "scripts"
        inbox = root / "03_ВХОДЯЩИЕ"
        wiki = root / "02_БАЗА_ИИ"
        personal = root / "01_МОЁ"
        for d in [scripts, inbox, wiki, personal]:
            d.mkdir()
        for name in ("dot_gemini", "nightly_maintenance", "sync_vault"):
            shutil.copyfile(ROOT / (name + ".py"), scripts / (name + ".py"))
        (root / "AGENTS.md").write_text("Тест")
        marker = personal / "Пример.md"
        marker.write_text("PRIVATE_SENTINEL")
        note = inbox / "secret-name.txt"
        note.write_text(NOTE)
        other = inbox / "other.md"
        other.write_text("OTHER_SENTINEL")
        sys.path.insert(0, str(scripts))
        import dot_gemini as dot
        if dot.wiki.VAULT_DIR != root.resolve() or dot.sync_vault.VAULT_DIR != root.resolve():
            raise RuntimeError("Тест допускается только во временной базе")
        dot.sync_vault.ensure_git_repo()
        if not live:
            dot.AGY = Path(sys.executable)
        def run(*args):
            capture = io.StringIO()
            with patch.object(sys, "argv", ["dot", *args]), redirect_stdout(capture):
                dot.main()
            return capture.getvalue()
        def rejected(*args):
            try:
                run(*args)
            except (ValueError, FileNotFoundError, SystemExit):
                return
            raise AssertionError(args)
        def row():
            status = json.loads(run("status"))
            assert NOTE not in str(status)
            return next(r for r in status["entries"] if r["file"] == note.name)
        def preview_args():
            shown = json.loads(run("inspect", note.name))
            assert shown["text"] == note.read_text().strip()
            return ("preview", note.name, "--allow-google", "--sha256", shown["sha256"])
        args = preview_args()
        assert row()["state"] == "pending"
        with patch.object(dot.subprocess, "run") as cli:
            rejected("preview", "../secret-name.txt", "--allow-google", "--sha256", "wrong")
            rejected("preview", note.name, "--sha256", dot.digest(note.read_bytes()))
            note.write_text("password=confidential")
            rejected(*args)
            note.write_text(NOTE + " Другая версия.")
            rejected(*args)
            note.write_text(NOTE)
            cli.assert_not_called()
            cli.return_value = subprocess.CompletedProcess([], 1, "", "quota")
            rejected(*args)
            assert row()["reason"] == "gemini_quota" and row()["google"] == "quota_reported"
            assert row()["google_permission_at"] and not row().get("write_approved_at")
            assert note not in dot.wiki.inbox_items() and other in dot.wiki.inbox_items()
            cli.assert_called_once()
            prompt = cli.call_args.kwargs["input"]
            assert "SENTINEL" not in prompt and note.name not in prompt
            cli.side_effect = subprocess.TimeoutExpired("agy", 140)
            rejected(*args)
            assert row()["reason"] == "gemini_timeout" and row()["google"] == "unconfirmed"
            cli.side_effect = None
            cli.return_value = subprocess.CompletedProcess([], 0, "{}", "")
            rejected(*args)
            assert row()["reason"] == "gemini_failed"
            assert not dot.CACHE.exists()
        data = dict(title="Открытие выставки", summary=NOTE, facts=[],
                    projects=[dict(name="Лунный_сад", note="Открытие 2031-03-17")],
                    topics=[], lessons=["Проверять проектор"], ideas=["Аудиогид"],
                    about_me=[], questions=[])
        cli = subprocess.CompletedProcess([], 0, json.dumps(dict(event="result", result=dict(
            status="SUCCESS", structured_output=dict(data, quote=NOTE[:30])))), "")
        def preview():
            if live:
                return run(*args).split()[-1]
            with patch.object(dot.subprocess, "run", return_value=cli):
                return run(*args).split()[-1]
        if not live:
            with patch.object(dot, "cache_draft", side_effect=OSError("PRIVATE_SENTINEL")):
                with patch.object(dot.subprocess, "run", return_value=cli):
                    rejected(*args)
            assert row()["reason"] == "draft_save_failed" and row()["google"] == "response_received"
        key = preview()
        assert not list(wiki.iterdir()) and note.read_text() == NOTE
        assert row()["state"] == "awaiting_approval" and row()["draft"] == key
        rejected("apply", key)
        if not live:
            run("decline", key)
            assert row()["state"] == "declined" and note.exists()
            rejected("apply", key, "--approve-write")
            old_key = key
            key = preview()
            assert key != old_key
            rejected("apply", old_key, "--approve-write")
            note.write_text(NOTE + " Изменение.")
            assert row()["reason"] == "source_changed"
            rejected("apply", key, "--approve-write")
            note.write_text(NOTE)
            rejected("apply", key, "--approve-write")
            key = preview()
            with patch.object(dot.wiki, "save_ingest", side_effect=OSError("PRIVATE_SENTINEL")):
                rejected("apply", key, "--approve-write")
            assert row()["reason"] == "apply_failed" and row()["write_approved_at"]
            rejected("apply", key, "--approve-write")
            # A change after a failed write blocks replay until the checkpoint is restored.
            wiki.joinpath("partial.md").write_text("Partial write")
            rejected("apply", key, "--approve-write", "--retry")
            wiki.joinpath("partial.md").unlink()
        with patch.object(dot, "generate", side_effect=AssertionError):
            run("apply", key, "--approve-write", *([] if live else ["--retry"]))
            assert row()["state"] == "applied" and not row()["in_queue"] and row()["archive"]
            assert (root / row()["archive"]).is_file() and row()["applied_at"]
            rejected("apply", key, "--approve-write")
            note.write_text(NOTE)
            rejected(*args)
        assert marker.read_text() == "PRIVATE_SENTINEL" and other.read_text() == "OTHER_SENTINEL"
        assert len(list(dot.wiki.SOURCES_DIR.glob("*.md"))) == 1
        assert list(dot.wiki.ARCHIVE_DIR.glob("*.txt"))[0].read_bytes() == NOTE.encode()
        assert "2031-03-17" in next(dot.wiki.SOURCES_DIR.glob("*.md")).read_text()
        assert "аудиогид" in dot.wiki.IDEAS_MD.read_text().lower()
        assert "проектор" in dot.wiki.FINDINGS_MD.read_text().lower()
        assert not dot.wiki.LOCK_FILE.exists()
        assert not dot.wiki.run_lint()["broken_links"]
        assert "Лунный_сад" in dot.wiki.INDEX_MD.read_text()
        # The original nightly workflow still calls the configured model.
        from collections import defaultdict
        other.write_text("Синтетическая заметка для проверки обычного разбора.")
        hashes = dot.wiki.archived_hashes()
        stats, report = defaultdict(int), defaultdict(list)
        with patch.object(dot.wiki, "llm_generate", return_value='{"title":"Контроль","summary":"Проверка"}'):
            dot.wiki.ingest_file(other, {}, hashes, stats, report)
            dot.wiki.ingest_file(note, {}, hashes, stats, report)
        assert stats["ingested"] == 1 and stats["dupes"] == 1
        print("OK — черновик, архив, ссылки, идеи, уроки и защита очереди")


if __name__ == "__main__":
    test(sys.argv[1:] == ["--live"])
