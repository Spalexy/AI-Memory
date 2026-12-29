# SPDX-FileCopyrightText: 2026 Aleksandr Pridacha (Spalexy)
# SPDX-License-Identifier: MIT
# License text: LICENSES/MIT.txt

"""Захват одной согласованной заметки из Dot, Codex, Claude Code или Antigravity. Сеть не используется."""
import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

import nightly_maintenance as wiki
from dot_gemini import digest, require

LOCAL = wiki.VAULT_DIR / "04_ЛОКАЛЬНО"
KINDS = ("решение", "статус", "идея", "урок", "исправление")


SOURCES = {"dot": ("Dot", "Dot"), "codex": ("Codex", "Codex"), "claude": ("Claude Code", "ClaudeCode"),
           "antigravity": ("Antigravity", "Antigravity")}


def render(data, source="dot"):
    require(source in SOURCES, "Неизвестный источник.")
    require(isinstance(data, dict) and set(data) == {"project", "kind", "text"},
            "Нужны только project, kind и text.")
    for key, limit in (("project", 90), ("kind", 20), ("text", 1200)):
        value = data[key]
        require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
                and value.isprintable() and not re.search(r"[<>\[\]`]", value),
                "Проверь формат и длину полей.")
    kind = data["kind"]
    require(kind in KINDS, "Личные сведения и неизвестные категории не принимаются.")
    require(len(data["text"]) >= 10, "Слишком коротко для самостоятельной заметки.")
    body = f"# {data['project']} — {kind}\n{data['text']}\n"
    require(wiki.hide_secrets(body) == body and not re.search(
        r"(?i)PRIVATE KEY|AIza[\w-]{30,}|(?:пароль|password|api[_ -]?key|token|секрет)\s*[:=]|"
        r"gh[pousr]_\w{30,}|[\w.+-]+@[\w.-]+\.\w+", body),
        "Возможный секрет или адрес. Убери его перед записью.")
    key = digest(" ".join(body.split()).encode())[:24]
    return f"{body}\nИсточник — разговор с {SOURCES[source][0]}, запись {date.today().isoformat()}.\n", key


def save(data, route, source="dot", workspace=None):
    body, key = render(data, source)
    require(route in ("local", "gemini"), "Неизвестный режим.")
    require(not any(p.is_symlink() for p in (LOCAL, wiki.INBOX_DIR, wiki.ARCHIVE_DIR)),
            "Вместо папки найдена ссылка.")
    target = LOCAL if route == "local" else wiki.INBOX_DIR
    if not wiki.take_lock():
        raise ValueError("Разбор уже идёт. Повтори позже.")
    try:
        for folder in (LOCAL, wiki.INBOX_DIR, wiki.ARCHIVE_DIR):
            for existing in folder.glob(f"*_{key}.md"):
                return {"state": "duplicate", "path": wiki.rel(existing)}
        if workspace and route == "gemini":
            from project_context import bind
            bind(workspace, data["project"])
        target.mkdir(mode=0o700, exist_ok=True)
        path = target / f"{date.today().isoformat()}_{SOURCES[source][1]}_{key}.md"
        with tempfile.NamedTemporaryFile(dir=target, mode="w", encoding="utf-8", newline="\n", delete=False) as fp:
            tmp = Path(fp.name)
            fp.write(body)
        try:
            os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return {"state": "saved", "path": wiki.rel(path), "route": route,
                "sha256": digest(body.encode("utf-8"))}
    finally:
        wiki.LOCK_FILE.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved", choices=("local", "gemini"))
    parser.add_argument("--source", choices=tuple(SOURCES), default="dot")
    parser.add_argument("--workspace", help="Корневая папка для общей карточки проекта")
    args = parser.parse_args()
    wiki.check_vault()
    data = json.load(sys.stdin)
    if not args.approved:
        print(render(data, args.source)[0], end="")
        return
    print(json.dumps(save(data, args.approved, args.source, args.workspace), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        print("Остановлено:", exc, file=sys.stderr)
        raise SystemExit(2)
