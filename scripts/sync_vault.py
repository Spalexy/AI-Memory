#!/usr/bin/env python3
"""
sync_vault.py — история версий базы AI-Memory в Git и (по желанию) синхронизация через твой приватный репозиторий.
Любую правку нейросети можно откатить за пару секунд, и ничего не теряется: откат — это тоже снимок.
Работает на Windows, macOS, Linux и Android (Termux). Нужен только git.

Запуск:
  python scripts/sync_vault.py --init             # завести историю версий и первый снимок
  python scripts/sync_vault.py                    # сохранить снимок (и синхронизироваться, если подключён remote и AUTO_PUSH=1)
  python scripts/sync_vault.py --message "до ИИ"  # снимок с подписью перед работой агента
  python scripts/sync_vault.py --history          # последние 15 снимков
  python scripts/sync_vault.py --undo             # откатить последний шаг (несохранённые правки — тоже шаг)
  python scripts/sync_vault.py --undo 3           # откатить последние 3 шага
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_DIR = SCRIPT_DIR.parent
NOWIN = {"creationflags": 0x08000000} if os.name == "nt" else {}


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


def check_vault() -> None:
    """Защита: скрипт работает только внутри настоящей папки AI-Memory (а не, скажем, в домашней папке)."""
    v = VAULT_DIR.resolve()
    ok = (v / "02_БАЗА_ИИ").is_dir() and ((v / "AGENTS.md").is_file() or (v / "CLAUDE.md").is_file())
    if not ok or v == Path.home().resolve() or v.parent == v:
        raise SystemExit(f"[!] Папка {v} не похожа на базу AI-Memory (рядом с папкой scripts должны лежать 02_БАЗА_ИИ и AGENTS.md). "
                         "Ради безопасности ничего не делаю: держи scripts внутри своей папки AI-Memory.")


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


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=str(VAULT_DIR), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", **NOWIN)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r


def ensure_git_repo() -> None:
    if (VAULT_DIR / ".git").exists():
        return
    git("init")
    git("config", "core.autocrlf", "false")   # файлы в истории байт в байт как на диске — одинаково на Windows и Mac
    # Подпись для снимков, только если git ещё не знает твоё имя (данные остаются на компьютере)
    if not git("config", "user.name", check=False).stdout.strip():
        git("config", "user.name", "AI-Memory")
    if not git("config", "user.email", check=False).stdout.strip():
        git("config", "user.email", "ai-memory@localhost")
    print("[OK] История версий заведена (локальный Git).")


def dirty() -> bool:
    return bool(git("status", "--porcelain").stdout.strip())


def commit_all(message: str) -> bool:
    ensure_git_repo()
    git("add", "-A")
    if not dirty():
        print("[OK] Изменений нет — снимок не нужен.")
        return False
    git("commit", "-q", "-m", message)
    print(f"[OK] Снимок сохранён: {message}")
    return True


def has_remote(name: str = "origin") -> bool:
    return name in git("remote", check=False).stdout.split()


def sync(message: str, push: bool) -> None:
    commit_all(message)
    if not has_remote("origin"):
        print("[i] Удалённый репозиторий не подключён — история хранится только на этом компьютере. "
              "Синхронизация с телефоном и вторым ПК — через Syncthing (ранбук, этап 6).")
        return
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if git("ls-remote", "--heads", "origin", branch, check=False).stdout.strip():
        print("[+] Забираю свежие изменения (git pull --rebase)…")
        r = git("pull", "--rebase", "--autostash", "origin", branch, check=False)
        if r.returncode != 0:
            print(f"[!] Не получилось забрать изменения, ничего не отправляю:\n{r.stderr.strip()}\n"
                  "Скорее всего, одна и та же заметка поменялась в двух местах. Попроси агента: «разреши конфликт git в AI-Memory».")
            git("rebase", "--abort", check=False)
            return
    if push:
        print("[+] Отправляю изменения в твой приватный репозиторий…")
        r = git("push", "-u", "origin", branch, check=False)
        print("[OK] Синхронизация завершена." if r.returncode == 0 else f"[!] git push не прошёл:\n{r.stderr.strip()}")
    else:
        print("[i] Отправка выключена (AUTO_PUSH=0 в scripts/.env) — изменения только забраны.")


def history(n: int = 15) -> None:
    ensure_git_repo()
    r = git("log", f"-n{n}", "--date=format:%Y-%m-%d %H:%M", "--pretty=format:%h  %ad  %s", check=False)
    print(r.stdout.strip() or "Снимков пока нет.")


def undo(steps: int) -> None:
    """Откат через git revert: файлы возвращаются как было, а сам «плохой» вариант остаётся в истории."""
    ensure_git_repo()
    if dirty():
        commit_all("снимок перед откатом (несохранённые правки)")
    total = int(git("rev-list", "--count", "HEAD").stdout.strip() or 0)
    steps = max(1, min(steps, total - 1))
    if total < 2:
        print("[i] Откатывать нечего: есть только первый снимок.")
        return
    shown = git("log", f"-n{steps}", "--pretty=format:  %h %s").stdout
    r = git("revert", "--no-edit", "--no-commit", f"HEAD~{steps}..HEAD", check=False)
    if r.returncode != 0:
        git("revert", "--abort", check=False)
        raise RuntimeError(f"откат не удался: {r.stderr.strip()}")
    git("commit", "-q", "-m", f"откат последних шагов: {steps}")
    print(f"[OK] Откатил шагов: {steps}. Что отменено:\n{shown}\nПередумал? Откати и этот откат: python scripts/sync_vault.py --undo")


def main() -> None:
    _fix_console()
    if shutil.which("git") is None:
        print("[!] Git не найден. Поставь его (Windows: winget install Git.Git, Mac: xcode-select --install, "
              "Linux: sudo apt install git, Android: pkg install git) и запусти ещё раз.")
        sys.exit(1)
    check_vault()
    env = load_env(SCRIPT_DIR / ".env")
    parser = argparse.ArgumentParser(description="История версий и синхронизация AI-Memory")
    parser.add_argument("--init", action="store_true", help="завести историю версий и первый снимок")
    parser.add_argument("--message", default="", help="подпись снимка")
    parser.add_argument("--push", action="store_true", help="отправить в удалённый репозиторий, даже если AUTO_PUSH=0")
    parser.add_argument("--history", action="store_true", help="показать последние снимки")
    parser.add_argument("--undo", nargs="?", const=1, type=int, metavar="N", help="откатить последние N шагов (по умолчанию 1)")
    args = parser.parse_args()

    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        if args.init:
            ensure_git_repo()
            commit_all(f"init: стартовая структура AI-Memory ({stamp})")
        elif args.history:
            history()
        elif args.undo is not None:
            undo(args.undo)
        else:
            sync(args.message or f"снимок AI-Memory ({stamp})", args.push or env.get("AUTO_PUSH", "0").strip() == "1")
    except RuntimeError as e:
        print(f"[!] {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
