#!/usr/bin/env python3
r"""
backup_vault.py — резервная копия базы AI-Memory в ZIP: с проверкой каждого файла и хранением последних 14 копий.
Вся база весит килобайты, поэтому копия легко помещается даже на флешку.

Запуск:
  python scripts/backup_vault.py                              # копия в папку backups/ внутри базы
  python scripts/backup_vault.py --dest E:\AI-Memory-backups   # копия на флешку или внешний диск
  python scripts/backup_vault.py --keep 30                     # хранить 30 последних копий

Папку и число копий можно один раз задать в scripts/.env: BACKUP_DIR= и BACKUP_KEEP_COUNT=.
Удаляет скрипт только свои старые копии AI-Memory_*.zip в папке бэкапов — больше ничего.
Восстановить: распакуй нужный ZIP в любое место и открой папку AI-Memory в Obsidian.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_DIR = SCRIPT_DIR.parent

EXCLUDE_DIRS = {".git", "backups", "__pycache__", ".trash", ".venv", "node_modules"}
EXCLUDE_FILES = {".env", ".DS_Store", "Thumbs.db", ".bot_state.json", ".nightly.lock"}
OWN_BACKUP_RE = re.compile(r"^AI-Memory_\d{4}-\d{2}-\d{2}_\d{6}\.zip$")   # удаляем только СВОИ старые копии
RESERVE_BYTES = 1024 ** 3                                                  # оставляем на диске минимум 1 ГБ


def _fix_console() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            if s is None:
                continue
            if s.isatty():
                s.reconfigure(errors="replace")                    # окно терминала: как есть
            else:
                s.reconfigure(encoding="utf-8", errors="replace")  # вывод читает ИИ-агент: UTF-8
        except Exception:
            pass


def load_env(path: Path) -> dict:
    env = dict(os.environ)
    if path.exists():
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def check_vault() -> None:
    """Защита: скрипт работает только внутри настоящей папки AI-Memory (а не, скажем, в домашней папке)."""
    v = VAULT_DIR.resolve()
    ok = (v / "02_БАЗА_ИИ").is_dir() and ((v / "AGENTS.md").is_file() or (v / "CLAUDE.md").is_file())
    if not ok or v == Path.home().resolve() or v.parent == v:
        raise SystemExit(f"[!] Папка {v} не похожа на базу AI-Memory (рядом с папкой scripts должны лежать 02_БАЗА_ИИ и AGENTS.md). "
                         "Ради безопасности ничего не делаю: держи scripts внутри своей папки AI-Memory.")


def collect_files(dest_resolved: Path) -> list:
    out = []
    for root, dirs, files in os.walk(VAULT_DIR):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        root_p = Path(root)
        if root_p.resolve() == dest_resolved or dest_resolved in root_p.resolve().parents:
            dirs[:] = []
            continue                                       # папку бэкапов внутрь бэкапа не кладём
        for fname in sorted(files):
            if fname in EXCLUDE_FILES or fname.endswith((".log", ".part")) or OWN_BACKUP_RE.match(fname):
                continue
            out.append(root_p / fname)
    return out


def run_backup(dest_dir: Path, keep_count: int) -> Path:
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SystemExit(f"[!] Не могу открыть папку для бэкапов {dest_dir}: {e}\n"
                         "Флешка или диск подключены? Путь можно поменять в scripts/.env (BACKUP_DIR=).")
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    archive_path = dest_dir / f"AI-Memory_{stamp}.zip"
    part_path = dest_dir / f"AI-Memory_{stamp}.part"
    files = collect_files(dest_dir.resolve())

    need = sum(f.stat().st_size for f in files if f.exists())
    free = shutil.disk_usage(str(dest_dir)).free
    if free < need + RESERVE_BYTES:                         # не забиваем диск до отказа
        raise SystemExit(f"[!] Мало места: свободно {free / 1024 ** 3:.1f} ГБ, а для копии и запаса нужно "
                         f"{(need + RESERVE_BYTES) / 1024 ** 3:.1f} ГБ. Бэкап не делаю. Освободи место или укажи "
                         "другую папку в scripts/.env (BACKUP_DIR=).")

    try:
        with zipfile.ZipFile(part_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for full in files:
                zf.write(full, arcname=f"AI-Memory/{full.relative_to(VAULT_DIR).as_posix()}")
        with zipfile.ZipFile(part_path, "r") as zf:            # проверка: каждый файл читается без ошибок
            bad = zf.testzip()
        if bad is not None:
            raise OSError(f"копия повреждена на файле {bad}")
        part_path.replace(archive_path)
    except (OSError, zipfile.BadZipFile) as e:
        part_path.unlink(missing_ok=True)                   # недописанную копию убираем, старые не трогаем
        raise SystemExit(f"[!] Бэкап не получился: {e}. Старые копии на месте — запусти ещё раз.")
    file_count = len(files)

    existing = sorted((p for p in dest_dir.iterdir() if p.is_file() and OWN_BACKUP_RE.match(p.name)),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for old in existing[keep_count:]:
        old.unlink(missing_ok=True)
        removed += 1

    size_kb = archive_path.stat().st_size / 1024.0
    print(f"[OK] Бэкап создан и проверен: {archive_path} ({file_count} файлов, {size_kb:.1f} КБ; старых копий убрано: {removed})")
    return archive_path


def main() -> None:
    _fix_console()
    env = load_env(SCRIPT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Резервная копия AI-Memory")
    parser.add_argument("--dest", default=env.get("BACKUP_DIR", "").strip(), help="папка для бэкапов")
    keep_env = env.get("BACKUP_KEEP_COUNT", "14").strip()
    parser.add_argument("--keep", type=int, default=int(keep_env) if keep_env.isdigit() else 14,
                        help="сколько последних копий хранить")
    args = parser.parse_args()
    check_vault()
    dest = Path(os.path.expanduser(args.dest)) if args.dest else (VAULT_DIR / "backups")
    run_backup(dest, max(1, args.keep))


if __name__ == "__main__":
    main()
