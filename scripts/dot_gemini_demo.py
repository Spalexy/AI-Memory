"""Standalone synthetic test for a local Dot task. Never reads the vault."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

AGY = Path.home() / ".local/bin/agy"
MODEL = "gemini-4-hydrogen-low"
NOTES = [
    "2030-04-01. Проект «Маяк». Утвердили открытие выставки на 2030-05-10.",
    "2030-04-02. Маяк. Рассматриваем аудиогид. Решения нет.",
    "2030-04-03. Маяк. Решили перенести открытие на 2030-05-17 из-за ремонта.",
    "2030-04-03. Маяк. Решили перенести открытие на 2030-05-17 из-за ремонта.",
    "2030-04-04. Маяк. Урок после репетиции — проверять проектор заранее.",
]
PROMPT = """Только анализ текста. Не используй инструменты, файлы и сеть.
Сведи пять вымышленных заметок в одну карточку. Верни только объект JSON.
Ключи: project (название без кавычек), current_date и old_date (даты открытия
YYYY-MM-DD), current_source и old_source (номера первых подтверждающих заметок,
целые), reason (причина переноса), duplicates (массив номеров повторных копий
без оригиналов), idea (суть идеи), idea_status (proposed или approved),
idea_source (номер), lesson (текст урока), lesson_source (номер).
""" + "\n".join(f"{i}. {s}" for i, s in enumerate(NOTES, 1))


def check(data):
    if not isinstance(data, dict):
        raise ValueError("Ожидался объект")
    def mentions(key, *parts):
        value = data.get(key)
        return isinstance(value, str) and all(p in value.lower() for p in parts)
    def source(key, n):
        return type(data.get(key)) is int and data[key] == n
    return {
        "проект": data.get("project") == "Маяк",
        "старый срок": data.get("old_date") == "2030-05-10" and source("old_source", 1),
        "новый срок и причина": data.get("current_date") == "2030-05-17"
        and source("current_source", 3) and mentions("reason", "ремонт"),
        "дубль": data.get("duplicates") == [4],
        "идея без утверждения": mentions("idea", "аудиогид")
        and data.get("idea_status") == "proposed" and source("idea_source", 2),
        "урок": mentions("lesson", "проектор", "провер") and source("lesson_source", 5),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic", action="store_true", required=True)
    parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="dot-gemini-test-"))
    print("Тестовая папка", folder, flush=True)
    env = {k: os.environ[k] for k in ("HOME", "USER", "PATH", "LANG", "TMPDIR") if k in os.environ}
    proc = subprocess.run([str(AGY), "--no-server", "--sandbox", "--mode", "plan",
                           "--disable-slash-commands", "--model", MODEL,
                           "--print-timeout", "120s", "--print", PROMPT],
                          cwd=folder, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=140)
    if proc.returncode:
        print("Ошибка agy", proc.returncode, proc.stderr[-500:])
        return 2
    raw = proc.stdout.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.split("\n", 1)[-1][:-3].strip()
    result = json.loads(raw)
    checks = check(result)
    print(json.dumps(checks, ensure_ascii=False))
    if not all(checks.values()):
        return 1
    for i, note in enumerate(NOTES, 1):
        (folder / f"Источник_{i}.md").write_text(f"# Источник {i}\n{note}\n", encoding="utf8")
    card = f"""# {result['project']}
Открытие выставки перенесли на {result['current_date']} (причина — {result['reason']}). [[Источник_{result['current_source']}]]

Прежняя дата {result['old_date']} устарела. [[Источник_{result['old_source']}]]
На обсуждении — {result['idea']}. [[Источник_{result['idea_source']}]]
Урок репетиции — {result['lesson']}. [[Источник_{result['lesson_source']}]]
[[Источник_{result['duplicates'][0]}]] повторяет [[Источник_{result['current_source']}]].
"""
    (folder / "Маяк.md").write_text(card, encoding="utf8")
    (folder / "report.json").write_text(json.dumps(
        dict(model=MODEL, answer=result, checks=checks), ensure_ascii=False, indent=2), encoding="utf8")
    print("6/6", folder / "Маяк.md")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print("Тест не завершён", type(error).__name__)
        raise SystemExit(2)
