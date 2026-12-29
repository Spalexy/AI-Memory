#!/usr/bin/env python3
"""
setup_schedule.py — ставит AI-Memory на автомат: ночной разбор, бот в фоне и регулярная синхронизация.
Windows — Планировщик заданий, macOS — launchd, Linux — cron и systemd --user, Android (Termux) — подсказка.

Запуск:
  python scripts/setup_schedule.py --print                       # только показать, что будет сделано (ничего не меняет)
  python scripts/setup_schedule.py --install-nightly --hour 2    # ночной разбор каждый день в 02:00
  python scripts/setup_schedule.py --install-bot                 # Telegram-бот сам запускается после входа в систему
  python scripts/setup_schedule.py --install-sync --every 30     # снимок и синхронизация каждые 30 минут
  python scripts/setup_schedule.py --remove                      # убрать все задачи AI-Memory
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_DIR = SCRIPT_DIR.parent
PY = Path(sys.executable)
NAMES = {"nightly": "AI-Memory-Nightly", "bot": "AI-Memory-TelegramBot", "sync": "AI-Memory-Sync"}
FILES = {"nightly": "nightly_maintenance.py", "bot": "telegram_inbox_bot.py", "sync": "sync_vault.py"}
IS_TERMUX = "com.termux" in os.environ.get("PREFIX", "")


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


# ───────────── Windows ─────────────

def ps_quote(s) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def windows_script(jobs: dict, hour: int, every: int) -> str:
    pyw = PY.with_name("pythonw.exe")
    exe = pyw if pyw.exists() else PY                      # pythonw — без чёрного окна по ночам
    lines = ["$ErrorActionPreference = 'Stop'"]
    for job in jobs:
        arg = '-X utf8 "' + str(SCRIPT_DIR / FILES[job]) + '"'
        action = (f"$a = New-ScheduledTaskAction -Execute {ps_quote(exe)} "
                  f"-Argument {ps_quote(arg)} -WorkingDirectory {ps_quote(VAULT_DIR)}")
        if job == "nightly":
            trig = f"$t = New-ScheduledTaskTrigger -Daily -At '{hour:02d}:00'"
            # Без -WakeToRun: спящий ноутбук не будим. На батарее задача не стартует (так Windows делает по умолчанию).
            sett = "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 4)"
            desc = ("AI-Memory: ночной разбор входящих, проверка, бэкап. Если компьютер был выключен или спал — "
                    "запустится, когда включишь. На батарее не запускается.")
        elif job == "bot":
            trig = "$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME"
            sett = ("$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
                    "-ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)")
            desc = "AI-Memory: Telegram-бот для заметок во входящие."
        else:
            trig = f"$t = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {every})"
            sett = ("$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
                    "-ExecutionTimeLimit (New-TimeSpan -Minutes 20)")
            desc = "AI-Memory: снимок в Git и синхронизация."
        lines += [action, trig, sett,
                  f"Register-ScheduledTask -TaskName {ps_quote(NAMES[job])} -Action $a -Trigger $t -Settings $s "
                  f"-Description {ps_quote(desc)} -Force | Out-Null"]
    return "\n".join(lines)


def windows_remove_script() -> str:
    return "\n".join(f"Unregister-ScheduledTask -TaskName {ps_quote(n)} -Confirm:$false -ErrorAction SilentlyContinue"
                     for n in NAMES.values())


def run_powershell(script: str) -> None:
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], check=True)


# ───────────── macOS ─────────────

def mac_plist(job: str, hour: int, every: int) -> tuple:
    label = f"com.aimemory.{job}"
    data = {
        "Label": label,
        "ProgramArguments": [str(PY), "-X", "utf8", str(SCRIPT_DIR / FILES[job])],
        "WorkingDirectory": str(VAULT_DIR),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"},
        "StandardOutPath": str(SCRIPT_DIR / f"launchd_{job}.log"),
        "StandardErrorPath": str(SCRIPT_DIR / f"launchd_{job}.log"),
        "ProcessType": "Background",                      # macOS даёт фоновой задаче поменьше ресурсов
    }
    if job == "nightly":
        data["StartCalendarInterval"] = {"Hour": hour, "Minute": 0}
    elif job == "bot":
        data["RunAtLoad"] = True
        data["KeepAlive"] = {"SuccessfulExit": False}      # упал — перезапуск; ошибка в настройках — не крутится по кругу
        data["ThrottleInterval"] = 60
    else:
        data["StartInterval"] = every * 60
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist", plistlib.dumps(data)


# ───────────── Linux / Termux ─────────────

def cron_line(job: str, hour: int, every: int) -> str:
    when = f"0 {hour} * * *" if job == "nightly" else f"*/{every} * * * *"
    return (f'{when} cd "{VAULT_DIR}" && "{PY}" -X utf8 "{SCRIPT_DIR / FILES[job]}" '
            f'>> "{SCRIPT_DIR / ("cron_" + job + ".log")}" 2>&1 # {NAMES[job]}')


def systemd_unit() -> str:
    return ("[Unit]\nDescription=AI-Memory Telegram-бот\nAfter=network-online.target\n\n"
            f"[Service]\nWorkingDirectory={VAULT_DIR}\nExecStart=\"{PY}\" -X utf8 \"{SCRIPT_DIR / FILES['bot']}\"\n"
            "Restart=on-failure\nRestartSec=30\n\n[Install]\nWantedBy=default.target\n")


def set_crontab(jobs: list, hour: int, every: int, remove_only: bool = False) -> None:
    if shutil.which("crontab") is None:
        raise SystemExit("[!] Нет crontab. Debian/Ubuntu: sudo apt install cron. Termux: pkg install cronie termux-services, "
                         "потом sv-enable crond и перезапусти Termux.")
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if r.returncode != 0 and "no crontab" not in (r.stderr or "").lower():
        raise SystemExit(f"[!] Не смог прочитать твой текущий crontab ({(r.stderr or '').strip()}). "
                         "Ничего не меняю, чтобы не потерять твои задачи.")
    cur = r.stdout if r.returncode == 0 else ""
    if cur.strip():                                        # копия прежнего расписания — на всякий случай
        saved = SCRIPT_DIR / f"crontab_backup_{dt.datetime.now():%Y-%m-%d_%H%M%S}.txt"
        saved.write_text(cur, encoding="utf-8")
        print(f"[i] Копия прежнего crontab: {saved}")
    keep = [l for l in cur.splitlines() if not any(f"# {NAMES[j]}" in l for j in ("nightly", "sync"))]
    if not remove_only:
        keep += [cron_line(j, hour, every) for j in jobs]
    subprocess.run(["crontab", "-"], input="\n".join(keep) + "\n", text=True, check=True)


# ───────────── запуск ─────────────

def main() -> None:
    _fix_console()
    ap = argparse.ArgumentParser(description="Расписание AI-Memory")
    ap.add_argument("--print", dest="dry", action="store_true", help="только показать, ничего не меняя")
    ap.add_argument("--install-nightly", action="store_true", help="ночной разбор каждый день")
    ap.add_argument("--install-bot", action="store_true", help="автозапуск Telegram-бота")
    ap.add_argument("--install-sync", action="store_true", help="регулярный снимок и синхронизация")
    ap.add_argument("--remove", action="store_true", help="убрать все задачи AI-Memory")
    ap.add_argument("--hour", type=int, default=2, help="час ночного разбора, 0–23 (по умолчанию 2)")
    ap.add_argument("--every", type=int, default=30, help="как часто синхронизировать, минут (по умолчанию 30)")
    a = ap.parse_args()
    if not 0 <= a.hour <= 23 or not 5 <= a.every <= 1440:
        raise SystemExit("[!] --hour от 0 до 23, --every от 5 до 1440 минут.")
    check_vault()
    jobs = [j for j, on in (("nightly", a.install_nightly), ("bot", a.install_bot), ("sync", a.install_sync)) if on]
    if a.dry and not jobs:
        jobs = ["nightly", "bot", "sync"]
    if not jobs and not a.remove:
        ap.print_help()
        return
    system = platform.system()
    print(f"Система: {'Android (Termux)' if IS_TERMUX else system}. Python: {PY}. База: {VAULT_DIR}")

    if system == "Windows":
        script = windows_remove_script() if a.remove else windows_script({j: 1 for j in jobs}, a.hour, a.every)
        print("PowerShell-команды:\n" + script)
        if not a.dry:
            run_powershell(script)
            print("[OK] Убраны задачи AI-Memory (если были)." if a.remove
                  else "[OK] Готово в Планировщике заданий: " + ", ".join(NAMES[j] for j in jobs))
            if "nightly" in jobs and not a.remove:
                print("[i] Ночью задача сработает, если ты вошёл в Windows. Был выключен — догонит при включении.")
        return

    if system == "Darwin":
        for job in (NAMES if a.remove else jobs):
            path, data = mac_plist(job, a.hour, a.every)
            print(f"[launchd] {path}" + ("" if a.remove else "\n" + data.decode("utf-8")))
            if a.dry:
                continue
            subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
            if a.remove:
                path.unlink(missing_ok=True)
                print(f"[OK] Убрано: {path.name}")
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                subprocess.run(["launchctl", "load", str(path)], check=True)
                print(f"[OK] {path.name} включён")
        if not a.remove and not a.dry and str(VAULT_DIR).startswith(str(Path.home() / "Documents")):
            print("[!] База лежит в «Документах»: macOS может не пустить туда фоновые задачи. "
                  "Надёжнее держать её в ~/AI-Memory.")
        return

    # Linux и Android (Termux)
    cron_jobs = [j for j in jobs if j != "bot"]
    for j in cron_jobs:
        print(f"[cron] {cron_line(j, a.hour, a.every)}")
    if "bot" in jobs:
        if IS_TERMUX or shutil.which("systemctl") is None:
            print("[бот] Здесь нет systemd. Запускай бота так: termux-wake-lock; python scripts/telegram_inbox_bot.py\n"
                  "      (или через приложение Termux:Boot, чтобы стартовал сам после перезагрузки).")
        else:
            print(f"[systemd --user] ~/.config/systemd/user/ai-memory-bot.service\n{systemd_unit()}")
    if a.dry:
        return
    if a.remove:
        set_crontab([], a.hour, a.every, remove_only=True)
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "disable", "--now", "ai-memory-bot.service"], capture_output=True)
            (Path.home() / ".config/systemd/user/ai-memory-bot.service").unlink(missing_ok=True)
        print("[OK] Задачи AI-Memory убраны.")
        return
    if cron_jobs:
        set_crontab(cron_jobs, a.hour, a.every)
        print("[OK] Задачи добавлены в cron.")
    if "bot" in jobs and not IS_TERMUX and shutil.which("systemctl"):
        svc = Path.home() / ".config/systemd/user/ai-memory-bot.service"
        svc.parent.mkdir(parents=True, exist_ok=True)
        svc.write_text(systemd_unit(), encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", "ai-memory-bot.service"], check=True)
        print("[OK] Бот запущен как сервис. Чтобы работал без входа в систему: sudo loginctl enable-linger $USER")


if __name__ == "__main__":
    main()
