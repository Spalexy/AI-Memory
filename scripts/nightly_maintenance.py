#!/usr/bin/env python3
"""
nightly_maintenance.py — ночной разбор и проверка базы AI-Memory (по идее LLM Wiki Андрея Карпати).
Чистый Python 3.8+, без сторонних библиотек.

Что делает за ночь, по порядку:
  1. Снимок в Git ДО любых правок. Любой шаг откатывается: python scripts/sync_vault.py --undo
  2. Расшифровывает голосовые из 03_ВХОДЯЩИЕ/ (если поставлен faster-whisper, см. ранбук, этап 4).
  3. Разбирает новые файлы из 03_ВХОДЯЩИЕ/ той нейросетью, которую ты выбрал (LLM_ENGINE в scripts/.env):
     ollama — локальная модель (Qwen, Gemma, Mistral, GPT-OSS…), api — облачная модель по ключу,
     agent — твой ИИ-агент по подписке (Claude Code, Codex, Gemini CLI). Результат один и тот же:
     - выжимка каждого файла -> 02_БАЗА_ИИ/Источники/,
     - новое по проектам и темам -> карточки в Проекты/ и Темы/ со ссылками [[...]],
     - уроки и ошибки -> Уроки/findings.md, идеи -> Проекты/Идеи.md.
     Папку 01_МОЁ/ НЕ трогает никогда: новые факты о тебе только предлагает в отчёте.
     Сырой файл не меняется: он переезжает в 03_ВХОДЯЩИЕ/_архив/. Точный дубль второй раз не разбирается.
  4. Обновляет оглавление INDEX.md и журнал LOG.md.
  5. Проверка базы (lint): битые ссылки, страницы-сироты, пустые заметки, дубли имён и текста.
  6. Предлагает 3 следующих шага по базе.
  7. Отчёт за ночь -> 02_БАЗА_ИИ/Журнал/Разбор_ГГГГ-ММ-ДД.md, бэкап (backup_vault.py), снимок в Git (sync_vault.py).

Запуск:
  python scripts/nightly_maintenance.py              # полный ночной прогон
  python scripts/nightly_maintenance.py --lint-only  # только проверка и оглавление: без модели, Git и бэкапа
  python scripts/nightly_maintenance.py --dry-run    # показать, что будет сделано, ничего не меняя
  python scripts/nightly_maintenance.py --check      # проверить, что выбранная нейросеть отвечает
  python scripts/nightly_maintenance.py --list-models gemma   # какие модели доступны (с фильтром)
  python scripts/nightly_maintenance.py --force      # разбирать, даже если ноутбук на батарее
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_DIR = SCRIPT_DIR.parent
HUMAN_DIR = VAULT_DIR / "01_МОЁ"
WIKI_DIR = VAULT_DIR / "02_БАЗА_ИИ"
INBOX_DIR = VAULT_DIR / "03_ВХОДЯЩИЕ"
ARCHIVE_DIR = INBOX_DIR / "_архив"
JOURNAL_DIR = WIKI_DIR / "Журнал"
SOURCES_DIR = WIKI_DIR / "Источники"
TOPICS_DIR = WIKI_DIR / "Темы"
PROJECTS_DIR = WIKI_DIR / "Проекты"
INDEX_MD = WIKI_DIR / "INDEX.md"
LOG_MD = WIKI_DIR / "LOG.md"
FINDINGS_MD = WIKI_DIR / "Уроки" / "findings.md"
IDEAS_MD = PROJECTS_DIR / "Идеи.md"
RUN_LOG = SCRIPT_DIR / "nightly.log"
LOCK_FILE = SCRIPT_DIR / ".nightly.lock"

TEXT_EXT = {".md", ".txt"}
AUDIO_EXT = {".ogg", ".oga", ".opus", ".m4a", ".mp3", ".wav"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"}
SKIP_NAMES = {"README.txt", ".gitkeep", ".DS_Store", "Thumbs.db", "desktop.ini"}
SKIP_DIRS = {".git", "backups", ".obsidian", ".trash", ".venv", "__pycache__", "node_modules"}
RESERVED = {"index", "log", "findings", "идеи", "agents", "claude", "readme", "lint_report"}
PENDING_MARK = "<!-- ждёт расшифровки -->"
AUTO_START = "<!-- AUTO:START — список ниже обновляет scripts/nightly_maintenance.py, свой текст пиши выше -->"
AUTO_END = "<!-- AUTO:END -->"
WIKILINK_RE = re.compile(r"!?\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")
SECRET_RE = re.compile(
    r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"          # токен Telegram-бота
    r"|\bsk-[A-Za-z0-9_-]{16,}\b"                # ключи OpenAI-подобных API
    r"|\b(?:\d[ -]?){15,18}\d\b"                 # похоже на номер карты
)
MAX_CHUNK = 6000      # знаков сырого текста на один вызов модели
MAX_CHUNKS = 12       # больше частей одного файла за ночь не разбираем (~70 тыс. знаков)
MAX_NEW_PAGES = 4     # новых страниц из одного файла, чтобы база не разрасталась мусором
MAX_TOUCHED = 12      # всего задетых страниц из одного файла
MAX_FILE_BYTES = 3_000_000   # файлы больше 3 МБ ночью не читаем: их лучше разобрать агентом по частям
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
NOWIN = {"creationflags": 0x08000000} if os.name == "nt" else {}   # без мигающих окон на Windows
DRY = False
FORCE = False


# ───────────────────────── мелкие помощники ─────────────────────────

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


def log(msg: str, to_file: bool = True) -> None:
    print(msg, flush=True)
    if DRY or not to_file:
        return
    try:
        if RUN_LOG.exists() and RUN_LOG.stat().st_size > 512_000:
            RUN_LOG.replace(RUN_LOG.with_suffix(".old.log"))
        with RUN_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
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
    """Защита: скрипты работают только внутри настоящей папки AI-Memory (а не, скажем, в домашней папке)."""
    v = VAULT_DIR.resolve()
    ok = (v / "02_БАЗА_ИИ").is_dir() and ((v / "AGENTS.md").is_file() or (v / "CLAUDE.md").is_file())
    if not ok or v == Path.home().resolve() or v.parent == v:
        raise SystemExit(f"[!] Папка {v} не похожа на базу AI-Memory (рядом с папкой scripts должны лежать 02_БАЗА_ИИ и AGENTS.md). "
                         "Ради безопасности ничего не делаю: держи scripts внутри своей папки AI-Memory.")


def on_battery() -> bool:
    """True, если ноутбук сейчас без зарядки: тогда тяжёлую модель не гоняем, чтобы не сажать и не греть его."""
    try:
        if os.name == "nt":
            import ctypes

            class _Power(ctypes.Structure):
                _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte),
                            ("saver", ctypes.c_ubyte), ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
            st = _Power()
            return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st))) and st.ac == 0
        if sys.platform == "darwin":
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
            return "Battery Power" in out
        ps = Path("/sys/class/power_supply")
        if ps.is_dir():
            mains = [d / "online" for d in ps.iterdir() if (d / "online").exists() and read(d / "type").strip() == "Mains"]
            return bool(mains) and all(read(f).strip() == "0" for f in mains)
    except Exception:
        pass
    return False


def nf(s: str) -> str:
    """Имя без учёта регистра и формы Unicode (macOS хранит «ё» и «й» разложенными)."""
    return unicodedata.normalize("NFC", str(s)).strip().lower()


def today() -> str:
    return dt.date.today().isoformat()


def rel(p: Path) -> str:
    try:
        return p.relative_to(VAULT_DIR).as_posix()
    except ValueError:
        return str(p)


def read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def write(p: Path, text: str) -> None:
    if DRY:
        log(f"  [проба] записал бы {rel(p)}")
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def move(src: Path, dst: Path) -> None:
    if DRY:
        log(f"  [проба] перенёс бы {rel(src)} -> {rel(dst)}")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


def unique_path(folder: Path, stem: str, ext: str) -> Path:
    p = folder / f"{stem}{ext}"
    n = 2
    while p.exists():
        p = folder / f"{stem}_{n}{ext}"
        n += 1
    return p


def strip_front(txt: str) -> str:
    if txt.startswith("---"):
        end = txt.find("\n---", 3)
        if end != -1:
            return txt[end + 4:]
    return txt


def hide_secrets(s: str) -> str:
    return SECRET_RE.sub("[скрыто]", s)


def clean_line(s, limit: int = 400) -> str:
    s = hide_secrets(re.sub(r"\s+", " ", str(s or "")).strip())
    return s[:limit]


def safe_name(name) -> str | None:
    s = unicodedata.normalize("NFC", str(name or "")).strip()
    s = re.sub(r"\.md$", "", s, flags=re.I)
    s = re.sub(r"[\s\-–—/\\.]+", "_", s)
    s = re.sub(r"[^\w]", "", s)
    s = re.sub(r"_+", "_", s).strip("_")[:60].strip("_")
    if len(s) < 2 or s.isdigit():
        return None
    if s.upper() in WIN_RESERVED:          # CON, NUL, COM1… Windows не даёт так называть файлы
        s += "_"
    return s


def inbox_attachment(link: str):
    """Вложение заметки — только файл прямо в 03_ВХОДЯЩИЕ. Пути наружу (../, C:/, /Users) игнорируются."""
    name = (link or "").strip()
    if not name or any(c in name for c in "/\\:") or name in (".", ".."):
        return None
    p = INBOX_DIR / name
    return p if p.is_file() else None


def text_key(s: str) -> str:
    return nf(re.sub(r"[\W_]+", " ", s)).strip()


def vault_files():
    for root, dirs, files in os.walk(VAULT_DIR):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            yield Path(root) / f


def wiki_pages() -> list:
    out = []
    for folder in (HUMAN_DIR, WIKI_DIR):
        if folder.exists():
            out.extend(p for p in sorted(folder.rglob("*.md")) if not (set(p.relative_to(VAULT_DIR).parts) & SKIP_DIRS))
    return out


def pages_by_stem() -> dict:
    pages = {}
    for p in wiki_pages():
        pages.setdefault(nf(p.stem), p)
    for p in VAULT_DIR.glob("*.md"):
        pages.setdefault(nf(p.stem), p)
    return pages


def oneliner(p: Path) -> str:
    for line in strip_front(read(p)).splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "---", "<!--", "```")) or nf(s).startswith("связано с"):
            continue
        s = re.sub(r"^[>*\-\s]+", "", s)
        s = s.replace("**", "").replace("__", "")
        s = WIKILINK_RE.sub(lambda m: m.group(1), s)
        return s[:110] + ("…" if len(s) > 110 else "")
    return ""


def insert_under_heading(text: str, heading: str, lines: list) -> str:
    """Новые строки — сразу под заголовком (новое сверху). Нет заголовка — создаёт его перед «Связано с:»."""
    block = "\n".join(lines)
    if heading in text:
        i = text.index(heading) + len(heading)
        return text[:i] + "\n" + block + text[i:]
    m = re.search(r"\n(Связано с:.*)\s*$", text, flags=re.S)
    if m:
        return text[:m.start()].rstrip() + f"\n\n{heading}\n{block}\n\n" + m.group(1).strip() + "\n"
    return text.rstrip() + f"\n\n{heading}\n{block}\n"


def add_unique_bullets(path: Path, title: str, heading: str, items: list) -> int:
    """items: [(ключ для сравнения, строка)]. Дубли (тот же смысл уже есть в файле) пропускает."""
    text = read(path) or f"# {title}\n\nСвязано с: [[INDEX]]\n"
    have = text_key(text)
    new = []
    for key, line in items:
        k = text_key(key)
        if k and k not in have:
            new.append(line)
            have += " " + k
    if new:
        write(path, insert_under_heading(text, heading, new))
    return len(new)


def append_log(kind: str, what: str) -> None:
    """Журнал в духе Карпати: одна строка на действие, удобно искать: grep "^## \\[" LOG.md"""
    head = "# LOG — журнал базы\n\nСюда по одной строке пишется всё, что происходило с базой: разборы, вопросы, проверки.\n"
    text = read(LOG_MD) or head
    write(LOG_MD, text.rstrip() + f"\n\n## [{today()}] {kind} | {what}\n")


# ───────────────────────── модель в Ollama ─────────────────────────

def ollama_ok(url: str) -> bool:
    try:
        urllib.request.urlopen(f"{url}/api/tags", timeout=3).read()
        return True
    except Exception:
        return False


def ollama_generate(url: str, model: str, prompt: str, as_json: bool = False, timeout: int = 900) -> str:
    payload = {"model": model, "prompt": prompt, "stream": False, "think": False,
               "options": {"num_ctx": 8192, "temperature": 0.2}}
    if as_json:
        payload["format"] = "json"
    for attempt in (1, 2):
        req = urllib.request.Request(f"{url}/api/generate", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")).get("response", "").strip()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if attempt == 1 and "think" in detail.lower():
                payload.pop("think", None)       # старая Ollama или модель без «размышлений»
                continue
            if e.code == 404 or "not found" in detail.lower():
                raise RuntimeError(f"модель {model} не скачана. Скачай: ollama pull {model}")
            raise RuntimeError(f"Ollama ответила {e.code}: {detail[:200]}")
    return ""


# ───────────────────────── какая нейросеть ведёт базу ─────────────────────────
# LLM_ENGINE в scripts/.env: ollama — локальная модель, api — облачная модель по ключу, agent — твой ИИ-агент по подписке.

AGENT_ARG = "Do the nightly AI-Memory task given on stdin. Write everything in Russian."
AGENT_CMDS = {   # только чтение и правка файлов внутри базы: без команд, без интернета, без MCP
    "claude": ["-p", AGENT_ARG, "--tools", "Read,Edit,Write,Glob,Grep", "--permission-mode", "acceptEdits",
               "--disallowedTools", "mcp__*"],
    "codex": ["exec", "--sandbox", "workspace-write", "--skip-git-repo-check", "-"],
    "gemini": ["-p", AGENT_ARG, "--approval-mode", "auto_edit"],
}
AGENT_MAX_FILES = 15
KEEP_ENV = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
            "CLAUDE_CODE_GIT_BASH_PATH"}   # это настройки входа самого человека — их оставляем
NO_JSON_MODE = set()   # модели, которые не умеют режим JSON: второй раз не спрашиваем
AGENT_TIMEOUT = 3600
PROTECTED = ("01_МОЁ", "scripts", "AGENTS.md", "CLAUDE.md")   # это ночью не меняет никто


def llm_config(env: dict) -> dict:
    engine = (env.get("LLM_ENGINE") or "ollama").strip().lower()
    return {
        "engine": engine if engine in ("ollama", "api", "agent") else "ollama",
        "ollama_url": (env.get("OLLAMA_URL") or "http://127.0.0.1:11434").strip().rstrip("/"),
        "ollama_model": (env.get("OLLAMA_MODEL") or "qwen3.5:4b").strip(),
        "api_url": (env.get("API_BASE_URL") or "https://openrouter.ai/api/v1").strip().rstrip("/"),
        "api_key": (env.get("API_KEY") or "").strip(),
        "api_model": (env.get("API_MODEL") or "").strip(),
        "agent": (env.get("AGENT_CLI") or "claude").strip().lower(),
        "agent_bin": (env.get("AGENT_BIN") or "").strip(),
    }


def llm_label(cfg: dict) -> str:
    if cfg["engine"] == "api":
        host = urllib.parse.urlparse(cfg["api_url"]).netloc or cfg["api_url"]
        return f"{cfg['api_model'] or '(модель не указана)'} через {host}"
    if cfg["engine"] == "agent":
        return f"агент {cfg['agent']}"
    return f"{cfg['ollama_model']} (локально, Ollama)"


def is_local_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")


def llm_ok(cfg: dict) -> tuple:
    """(готово ли, почему нет) — без лишних платных запросов."""
    if cfg["engine"] == "api":
        if not cfg["api_model"]:
            return False, "в scripts/.env не указана модель API_MODEL"
        if not cfg["api_key"] and not is_local_url(cfg["api_url"]):
            return False, "в scripts/.env нет ключа API_KEY"
        if cfg["api_url"].startswith("http://") and not is_local_url(cfg["api_url"]):
            return False, "адрес API без https — ключ ушёл бы открытым текстом, не отправляю"
        return True, ""
    if cfg["engine"] == "agent":
        if cfg["agent"] not in AGENT_CMDS:
            return False, f"AGENT_CLI={cfg['agent']}: умею claude, codex или gemini"
        return (True, "") if agent_exe(cfg) else (False, f"не нашёл команду {cfg['agent']} — агент установлен?")
    return (True, "") if ollama_ok(cfg["ollama_url"]) else (False, f"Ollama ({cfg['ollama_url']}) не отвечает")


def api_error(code: int, detail: str, model: str) -> str:
    detail = hide_secrets(detail)[:200]
    if code in (401, 403):
        return "ключ API не принят — проверь API_KEY в scripts/.env"
    if code == 402:
        return "на счёте сервиса закончились деньги — пополни баланс"
    if code == 404:
        return f"модель {model} не найдена — проверь API_MODEL (список: python scripts/nightly_maintenance.py --list-models)"
    if code == 429:
        return "сервис просит подождать (лимит запросов) — попробую следующей ночью"
    return f"сервис ответил {code}: {detail}"


def api_generate(cfg: dict, prompt: str, as_json: bool = False, timeout: int = 600) -> str:
    ok, why = llm_ok(cfg)
    if not ok:
        raise RuntimeError(why)
    body = {"model": cfg["api_model"], "messages": [{"role": "user", "content": prompt}], "temperature": 0.2}
    if as_json and cfg["api_model"] not in NO_JSON_MODE:
        body["response_format"] = {"type": "json_object"}
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    for attempt in (1, 2):
        req = urllib.request.Request(cfg["api_url"] + "/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if attempt == 1 and "response_format" in body and e.code in (400, 422):
                body.pop("response_format")              # модель не умеет режим JSON — просим словами
                NO_JSON_MODE.add(cfg["api_model"])
                continue
            raise RuntimeError(api_error(e.code, detail, cfg["api_model"]))
        msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
        return str(content).strip()
    return ""


def llm_generate(cfg: dict, prompt: str, as_json: bool = False, timeout: int = 900) -> str:
    if cfg["engine"] == "api":
        return api_generate(cfg, prompt, as_json, timeout=min(timeout, 600))
    return ollama_generate(cfg["ollama_url"], cfg["ollama_model"], prompt, as_json, timeout)


def list_models(cfg: dict, flt: str = "") -> list:
    if cfg["engine"] == "api":
        headers = {"Authorization": "Bearer " + cfg["api_key"]} if cfg["api_key"] else {}
        req = urllib.request.Request(cfg["api_url"] + "/models", headers=headers)
        data = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
        ids = [m.get("id", "") for m in data.get("data", [])]
    else:
        data = json.loads(urllib.request.urlopen(f"{cfg['ollama_url']}/api/tags", timeout=10).read().decode("utf-8"))
        ids = [m.get("name", "") for m in data.get("models", [])]
    return sorted(i for i in ids if i and flt.lower() in i.lower())


def agent_path_env() -> str:
    extra = [Path.home() / ".local" / "bin", Path.home() / ".npm-global" / "bin", Path("/opt/homebrew/bin"),
             Path("/usr/local/bin")]
    if os.name == "nt" and os.environ.get("APPDATA"):
        extra.append(Path(os.environ["APPDATA"]) / "npm")
    return os.pathsep.join([os.environ.get("PATH", "")] + [str(x) for x in extra])


def agent_exe(cfg: dict):
    if cfg["agent_bin"]:
        p = Path(os.path.expanduser(cfg["agent_bin"]))
        return str(p) if p.is_file() else None
    return shutil.which(cfg["agent"], path=agent_path_env())


def decode_out(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:                       # сообщения самой Windows приходят в кодировке консоли
        return data.decode("oem" if os.name == "nt" else "latin-1", "replace")


def kill_tree(proc) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, **NOWIN)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        pass


def run_agent(cfg: dict, task: str, timeout: int = AGENT_TIMEOUT) -> str:
    ok, why = llm_ok(cfg)
    if not ok:
        raise RuntimeError(why)
    env = dict(os.environ)
    exe = agent_exe(cfg)
    env["PATH"] = os.pathsep.join([str(Path(exe).parent), agent_path_env()])   # рядом с агентом часто лежит его node
    if "CLAUDECODE" in env:              # ночь запустили из окна Claude Code: служебные переменные того окна не передаём
        for k in list(env):
            if k not in KEEP_ENV and (k in ("CLAUDE_PID", "CLAUDE_EFFORT") or k.startswith(
                    ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_SDK", "CLAUDE_PLUGIN", "CLAUDE_PREVIEW", "MCP_"))):
                env.pop(k)
    extra = {"creationflags": 0x08000000 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen([exe] + AGENT_CMDS[cfg["agent"]], cwd=str(VAULT_DIR), env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)
    try:
        out, err = (decode_out(x) for x in proc.communicate(task.encode("utf-8"), timeout=timeout))
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        raise RuntimeError(f"агент не уложился в {max(1, round(timeout / 60))} мин — остановил его, остальное доделает следующей ночью")
    if proc.returncode != 0:
        lines = [l for l in ((err or "") + "\n" + (out or "")).splitlines() if l.strip()]
        raise RuntimeError(f"агент завершился с ошибкой: {hide_secrets(lines[-1])[:300] if lines else proc.returncode}. "
                           "Открой его один раз руками — может, нужно заново войти в аккаунт.")
    return out or ""


def protect_snapshot() -> dict:
    snap = {}
    for name in PROTECTED:
        base = VAULT_DIR / name
        files = [base] if base.is_file() else ([p for p in base.rglob("*") if p.is_file()] if base.is_dir() else [])
        for f in files:
            if {"__pycache__", ".venv"} & set(f.parts) or f.name.startswith(".nightly") or f.suffix == ".log":
                continue                                        # .venv — сотни мегабайт библиотек, их агенту не дать и так
            if f.stat().st_size > 5_000_000:
                continue
            try:
                snap[f] = f.read_bytes()
            except OSError:
                pass
    return snap


def protect_restore(snap: dict) -> list:
    """Вернуть 01_МОЁ, scripts и правила как были. Возвращает список того, что пришлось чинить."""
    fixed = []
    if not WIKI_DIR.is_dir() and not INBOX_DIR.is_dir():   # базу целиком перенесли или удалили — на пустом месте ничего не создаём
        return fixed
    for f, data in snap.items():
        try:
            if not f.exists() or f.read_bytes() != data:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(data)
                fixed.append(rel(f))
        except OSError:
            pass
    for name in PROTECTED:
        base = VAULT_DIR / name
        if base.is_dir():
            for f in base.rglob("*"):
                if f.is_file() and f not in snap and "__pycache__" not in f.parts and f.suffix != ".log" \
                        and not f.name.startswith(("crontab_backup_", ".bot_state", ".nightly", ".env")) and ".venv" not in f.parts:
                    fixed.append(rel(f) + " (новый файл — оставил, проверь)")
    return fixed


AGENT_TASK = """Ночное задание для базы памяти AI-Memory. Ты в её папке. Человек спит — ничего не спрашивай, делай сам и аккуратно.

1. Прочитай AGENTS.md (правила базы) и 02_БАЗА_ИИ/INDEX.md.
2. Разбери по очереди эти файлы из 03_ВХОДЯЩИЕ/:
{files}
   Для каждого файла:
   - выжимка — новая страница в 02_БАЗА_ИИ/Источники/ с именем {date}_Короткая_тема.md;
   - новое — в карточки 02_БАЗА_ИИ/Проекты/ и 02_БАЗА_ИИ/Темы/: дописывай, а не переписывай; нет карточки — создай; ставь ссылки [[Имя_файла]];
   - уроки и ошибки — в 02_БАЗА_ИИ/Уроки/findings.md, идеи — строкой «- [ ] …» в 02_БАЗА_ИИ/Проекты/Идеи.md;
   - строка в 02_БАЗА_ИИ/LOG.md: «## [{date}] разбор | что сделал».
   Точный дубль уже разобранного — ничего не создавай, просто отметь файл как разобранный.
3. Проверь, что ссылки [[...]] на новых и изменённых страницах ведут на существующие файлы.
4. Нельзя: менять 01_МОЁ/, AGENTS.md, CLAUDE.md, scripts/ и файлы в 03_ВХОДЯЩИЕ/ (сырые файлы в архив перенесёт скрипт); удалять что-либо; запускать программы; ходить в интернет. Пароли, ключи и номера карт не переписывай.
5. В конце ответь коротко, по-русски и тепло:
   - что разобрал и что нового появилось в базе;
   - факты о человеке, которые стоит внести в 01_МОЁ (если есть) — он впишет сам;
   - 3 конкретных шага, что можно сделать из его заметок дальше, по одной фразе.
   Самой последней строкой напиши: РАЗОБРАНО: имя1 | имя2 (имена файлов из списка, которые ты действительно разобрал).
"""


def agent_night(cfg: dict, items: list, stats: dict, rep: dict) -> str:
    batch = items[:AGENT_MAX_FILES]
    if len(items) > len(batch):
        rep["errors"].append(f"Во входящих {len(items)} файлов, за ночь агент берёт {AGENT_MAX_FILES} — остальные завтра.")
    files = "\n".join(f"   - 03_ВХОДЯЩИЕ/{p.name}" for p in batch)
    task = AGENT_TASK.format(files=files, date=today())
    if DRY:
        log(f"  [проба] отдал бы агенту {cfg['agent']} файлов: {len(batch)}")
        return ""
    snap = protect_snapshot()
    before = {f: f.stat().st_mtime for f in WIKI_DIR.rglob("*.md")}
    log(f"[+] Передаю агенту {cfg['agent']} файлов: {len(batch)} (до {AGENT_TIMEOUT // 60} мин)…")
    try:
        out = run_agent(cfg, task)
    finally:
        fixed = protect_restore(snap)
        if fixed:
            log(f"[!] Агент трогал защищённые файлы — вернул как было: {', '.join(fixed[:8])}")
            rep["errors"].append("Агент пытался менять защищённые файлы, вернул как было: " + ", ".join(fixed[:8]))
    lines = out.strip().splitlines()
    mark = next((l for l in reversed(lines) if l.strip().upper().startswith("РАЗОБРАНО")), "")
    names = {nf(x.strip().split("/")[-1]) for x in mark.split(":", 1)[-1].split("|") if x.strip()} if mark else set()
    moved = 0
    for p in batch:
        if nf(p.name) in names and p.exists():
            move_to_archive(p)
            moved += 1
    if not mark:
        rep["errors"].append("Агент не отметил, что разобрал, — файлы остались во входящих (ничего не потерялось).")
    stats["ingested"] += moved
    after = list(WIKI_DIR.rglob("*.md"))
    stats["created"] += sum(1 for f in after if f not in before)
    stats["touched"] += sum(1 for f in after if f in before and f.stat().st_mtime != before[f])
    summary = "\n".join(l for l in lines if l is not mark).strip()
    append_log("разбор", f"ночью агент {cfg['agent']} разобрал файлов: {moved}")
    log(f"[OK] Агент закончил, разобрано файлов: {moved}")
    return hide_secrets(summary)[-3500:]


def parse_json(text: str):
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", text or "", flags=re.S)
        if m:
            try:
                data = json.loads(m.group(0))
                return data if isinstance(data, dict) else None
            except Exception:
                return None
    return None


# ───────────────────────── голосовые ─────────────────────────

WHISPER_CODE = r"""
import sys, json
from faster_whisper import WhisperModel
m = WhisperModel(sys.argv[1], device="auto", compute_type="int8")
out = {}
for p in sys.argv[2:]:
    segs, info = m.transcribe(p, vad_filter=True)
    out[p] = " ".join(s.text.strip() for s in segs).strip()
print(json.dumps(out))
"""


def whisper_python():
    """Python, в котором стоит faster-whisper: текущий или scripts/.venv (ранбук, этап 4)."""
    venv = SCRIPT_DIR / ".venv"
    for c in (Path(sys.executable), venv / "Scripts" / "python.exe", venv / "bin" / "python"):
        if c.exists():
            try:
                r = subprocess.run([str(c), "-c", "import faster_whisper"], capture_output=True, timeout=60, **NOWIN)
                if r.returncode == 0:
                    return c
            except Exception:
                pass
    return None


def transcribe_audio(paths: list, env: dict | None = None):
    """Возвращает {путь: текст} или None, если расшифровка не настроена. Всё локально, без интернета
    (только при самом первом запуске faster-whisper скачивает модель распознавания)."""
    py = whisper_python()
    if py is None or not paths:
        return None
    env = env or load_env(SCRIPT_DIR / ".env")
    model = (env.get("WHISPER_MODEL") or "small").strip()
    r = subprocess.run([str(py), "-c", WHISPER_CODE, model, *[str(p) for p in paths]],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600, **NOWIN)
    if r.returncode != 0:
        err = [l for l in (r.stderr or "").splitlines() if l.strip()]
        raise RuntimeError(err[-1].strip()[-300:] if err else f"код выхода {r.returncode}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def handle_voice(env: dict, stats: dict) -> None:
    if not INBOX_DIR.exists():
        return
    audio = [p for p in sorted(INBOX_DIR.iterdir()) if p.is_file() and p.suffix.lower() in AUDIO_EXT]
    notes = [p for p in INBOX_DIR.iterdir()
             if p.is_file() and p.suffix.lower() in TEXT_EXT and p.stat().st_size <= MAX_FILE_BYTES]
    pending_notes = [p for p in notes if PENDING_MARK in read(p)]
    referenced = {nf(m.group(1)) for p in notes for m in WIKILINK_RE.finditer(read(p))}
    loose = [a for a in audio if nf(a.name) not in referenced]          # аудио, которое кинули руками
    if not pending_notes and not loose:
        return
    targets = {}
    for n in pending_notes:
        for m in WIKILINK_RE.finditer(read(n)):
            a = inbox_attachment(m.group(1))
            if a is not None and a.suffix.lower() in AUDIO_EXT:
                targets[a] = n
    for a in loose:
        targets[a] = None
    if DRY:
        log(f"  [проба] голосовых к расшифровке: {len(targets)}")
        return
    try:
        texts = transcribe_audio(list(targets), env)
    except Exception as e:
        log(f"[!] Расшифровка голосовых не удалась: {e}")
        texts = None
    if texts is None:
        stats["voice_waiting"] = len(targets)
        log(f"[i] Голосовых ждут расшифровки: {len(targets)} (поставь faster-whisper — ранбук, этап 4).")
        return
    for a, note in targets.items():
        text = clean_line(texts.get(str(a), ""), 20000) or "(тишина или неразборчиво)"
        if note is None:
            note = unique_path(INBOX_DIR, a.stem, ".md")
            write(note, f"# Голосовая заметка ({today()})\n\n![[{a.name}]]\n\n{text}\n")
        else:
            write(note, read(note).replace(PENDING_MARK, text, 1))
        stats["voice_done"] += 1
    log(f"[OK] Голосовых расшифровано: {stats['voice_done']}")


# ───────────────────────── разбор входящих ─────────────────────────

INGEST_PROMPT = """Ты аккуратный библиотекарь личной базы знаний AI-Memory (идея LLM Wiki).
Тебе дают список страниц базы и кусок нового сырого файла. Вытащи из файла главное и верни СТРОГО JSON, без пояснений:
{{
  "title": "короткое название файла, 2–6 слов",
  "summary": "о чём файл, 1–3 предложения",
  "facts": ["главные факты и мысли, коротко, до 8 штук"],
  "projects": [{{"name": "Название_проекта", "note": "что нового по проекту, одна фраза"}}],
  "topics": [{{"name": "Название_темы", "note": "что нового по теме, одна фраза"}}],
  "lessons": ["ошибки, грабли и правила на будущее"],
  "ideas": ["идеи и планы на будущее"],
  "about_me": ["новые факты о самом владельце: привычки, вкусы, цели"],
  "questions": ["что стоит уточнить у владельца"]
}}
Правила:
- Пиши по-русски, коротко и только то, что есть в файле. Ничего не выдумывай.
- name — 1–4 слова через подчёркивание. Если подходящая страница уже есть в списке, возьми ТОЧНО её имя.
- Темы — люди, техника, программы, места, понятия. Не дроби: лучше 2–3 крупные темы, чем 10 мелких.
- Пароли, ключи, номера карт и документов не переписывай никогда.
- Если раздел пустой, оставь пустой список [].

СТРАНИЦЫ БАЗЫ:
{catalog}

ФАЙЛ «{name}» (часть {part} из {parts}):
{text}
"""


def catalog_text(limit: int = 3500) -> str:
    rows = []
    for p in wiki_pages():
        if JOURNAL_DIR in p.parents or p in (INDEX_MD, LOG_MD):
            continue
        rows.append(f"- {p.stem} ({p.parent.name}): {oneliner(p)}")
    txt = "\n".join(rows)
    return txt[:limit] if txt else "(пока пусто)"


def split_chunks(text: str) -> list:
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        while len(para) > MAX_CHUNK:
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:MAX_CHUNK])
            para = para[MAX_CHUNK:]
        if cur and len(cur) + len(para) + 2 > MAX_CHUNK:
            out.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur.strip():
        out.append(cur)
    return out


def as_list(x) -> list:
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def merge_results(results: list) -> dict:
    m = {"title": "", "summary": [], "facts": [], "projects": [], "topics": [],
         "lessons": [], "ideas": [], "about_me": [], "questions": []}
    seen = set()
    for r in results:
        if not m["title"] and clean_line(r.get("title")):
            m["title"] = clean_line(r.get("title"), 80)
        s = clean_line(r.get("summary"), 600)
        if s:
            m["summary"].append(s)
        for k in ("facts", "lessons", "ideas", "about_me", "questions"):
            for x in as_list(r.get(k)):
                x = clean_line(x)
                if x and (k, text_key(x)) not in seen:
                    seen.add((k, text_key(x)))
                    m[k].append(x)
        for k in ("projects", "topics"):
            for x in as_list(r.get(k)):
                name, note = (x.get("name"), x.get("note")) if isinstance(x, dict) else (x, "")
                stem = safe_name(name)
                if not stem:
                    continue
                note = clean_line(note, 300)
                found = next((e for e in m[k] if nf(e[0]) == nf(stem)), None)
                if found is None:
                    m[k].append([stem, note])
                elif note and note not in found[1]:
                    found[1] = f"{found[1]}; {note}".strip("; ")
    return m


def archived_hashes() -> set:
    out = set()
    if ARCHIVE_DIR.exists():
        for p in ARCHIVE_DIR.iterdir():
            if p.is_file() and p.suffix.lower() in TEXT_EXT:
                out.add(hashlib.sha256(text_key(read(p)).encode("utf-8")).hexdigest())
    return out


def move_to_archive(item: Path, prefix: str = "", *, attachments=True) -> Path:
    raw = read(item)
    stem = item.stem if re.match(r"\d{4}-\d{2}-\d{2}", item.stem) else f"{today()}_{item.stem}"
    dest = unique_path(ARCHIVE_DIR, f"{prefix}{stem}", item.suffix)
    move(item, dest)
    if not attachments:
        return dest
    for m in WIKILINK_RE.finditer(raw):                      # вложения заметки (голос, фото) — туда же, имя не меняем
        att = inbox_attachment(m.group(1))
        if att is not None and att.suffix.lower() in AUDIO_EXT | IMAGE_EXT and not (ARCHIVE_DIR / att.name).exists():
            move(att, ARCHIVE_DIR / att.name)
    return dest


def ingest_file(item: Path, cfg: dict, hashes: set, stats: dict, rep: dict) -> None:
    if item.stat().st_size > MAX_FILE_BYTES:
        raise RuntimeError("файл больше 3 МБ — ночью такой не читаю. Попроси агента: «разбери этот файл по частям»")
    raw = read(item).strip()
    meaning = WIKILINK_RE.sub("", re.sub(r"^#.*$", "", raw, flags=re.M))
    if len(text_key(meaning)) < 10:
        move_to_archive(item, "пустой_")
        rep["done"].append(f"`{item.name}` — текста нет (пусто или только вложение), убрал в архив")
        return
    h = hashlib.sha256(text_key(raw).encode("utf-8")).hexdigest()
    if h in hashes:
        dest = move_to_archive(item, "дубль_")
        rep["done"].append(f"`{item.name}` — точный дубль уже разобранного, убрал в архив без разбора")
        append_log("разбор", f"дубль, пропущен ({item.name} -> {dest.name})")
        stats["dupes"] += 1
        return
    parts = split_chunks(raw)
    cut = len(parts) > MAX_CHUNKS
    parts = parts[:MAX_CHUNKS]
    results, cat = [], catalog_text()
    for i, part in enumerate(parts, 1):
        prompt = INGEST_PROMPT.format(catalog=cat, name=item.name, part=i, parts=len(parts), text=hide_secrets(part))
        answer = llm_generate(cfg, prompt, as_json=True)
        data = parse_json(answer)
        if data is None:
            data = {"summary": answer[:600]}
        results.append(data)
        log(f"    часть {i}/{len(parts)} готова")
    save_ingest(item, results, cut, stats, rep)
    hashes.add(h)


def save_ingest(item, results, cut, stats, rep, *, attachments=True) -> Path:
    """Запись разобранных данных без запроса к модели."""
    m = merge_results(results)
    title = m["title"] or item.stem.replace("_", " ")
    date = today()
    src_stem = unique_path(SOURCES_DIR, safe_name(f"{date}_{title}") or f"{date}_источник", ".md").stem

    pages = pages_by_stem()
    links, touched, created = [], [], []
    for kind, folder in (("projects", PROJECTS_DIR), ("topics", TOPICS_DIR)):
        for stem, note in m[kind]:
            if nf(stem) in RESERVED or len(touched) >= MAX_TOUCHED:
                continue
            page = pages.get(nf(stem))
            if page is not None:
                links.append(page.stem)
                if HUMAN_DIR in page.parents or JOURNAL_DIR in page.parents or SOURCES_DIR in page.parents \
                        or page.parent == VAULT_DIR:
                    continue                                    # 01_МОЁ и служебное — только ссылка, без записи
                bullet = f"- {date}: {note or 'упоминается'} — из [[{src_stem}]]"
                write(page, insert_under_heading(read(page), "## Новое из источников", [bullet]))
                touched.append(page.stem)
            else:
                if len(created) >= MAX_NEW_PAGES:
                    continue
                page = folder / f"{stem}.md"
                write(page, f"# {stem.replace('_', ' ')}\n\n{note or 'Страница появилась при ночном разборе.'}\n\n"
                            f"## Новое из источников\n- {date}: {note or 'первое упоминание'} — из [[{src_stem}]]\n\n"
                            f"Связано с: [[INDEX]]\n")
                pages[nf(stem)] = page
                links.append(stem)
                created.append(stem)
                touched.append(stem)

    n_less = add_unique_bullets(FINDINGS_MD, "Журнал уроков и прошлых ошибок (findings)", "## Из ночных разборов",
                                [(l, f"- {l} — из [[{src_stem}]]") for l in m["lessons"]])
    n_ideas = add_unique_bullets(IDEAS_MD, "Идеи", "## Новые идеи",
                                 [(i, f"- [ ] {i} — из [[{src_stem}]] ({date})") for i in m["ideas"]])

    dest = move_to_archive(item, attachments=attachments)
    lines = ["---", "тип: источник", f"дата: {date}", f"сырой_файл: {rel(dest)}", "---", "", f"# {title}", ""]
    if m["summary"]:
        lines += [f"> {' '.join(m['summary'])[:900]}", ""]
    for head, key in (("## Главное", "facts"), ("## Идеи", "ideas"), ("## Уроки", "lessons"), ("## Что уточнить", "questions")):
        if m[key]:
            lines += [head] + [f"- {x}" for x in m[key]] + [""]
    if cut:
        lines += [f"_Файл большой: разобраны первые {MAX_CHUNKS} частей. Остальное — попроси агента: «разбери до конца {dest.name}»._", ""]
    uniq_links = list(dict.fromkeys(links))
    if uniq_links:
        lines += ["## Связано", ", ".join(f"[[{s}]]" for s in uniq_links), ""]
    lines += [f"Сырой файл: [[{dest.name}]]", "", "Связано с: [[INDEX]]"]
    write(SOURCES_DIR / f"{src_stem}.md", "\n".join(lines) + "\n")

    stats["ingested"] += 1
    stats["created"] += len(created)
    stats["touched"] += len(touched)
    rep["done"].append(f"[[{src_stem}]] — {title}" + (f" (новых страниц: {len(created)}, обновлено: {len(touched) - len(created)}"
                                                       f", уроков: {n_less}, идей: {n_ideas})"))
    rep["about_me"] += [f"{x} (из [[{src_stem}]])" for x in m["about_me"]]
    rep["questions"] += m["questions"]
    append_log("разбор", f"{title} ({item.name}) -> [[{src_stem}]], задето страниц: {len(touched)}")
    log(f"[OK] Разобран {item.name} -> {rel(SOURCES_DIR / (src_stem + '.md'))}")
    return dest


DOT_QUEUE_STATE = VAULT_DIR / ".git" / "dot-queue"


def dot_queue_record(name):
    return DOT_QUEUE_STATE / (hashlib.sha256(name.encode()).hexdigest() + ".json")


def dot_queue_item(name):
    return bool(re.fullmatch(
        r"\d{4}-\d{2}-\d{2}_(?:Dot|Codex|ClaudeCode|Antigravity)_[a-f0-9]{24}\.md", name
    )) or dot_queue_record(name).exists()


def inbox_items() -> list:
    if not INBOX_DIR.exists():
        return []
    return [p for p in sorted(INBOX_DIR.iterdir(), key=lambda x: x.stat().st_mtime)
            if p.is_file() and p.suffix.lower() in TEXT_EXT and p.name not in SKIP_NAMES and not p.name.startswith(".")
            and not dot_queue_item(p.name)
            and (p.stat().st_size > MAX_FILE_BYTES or PENDING_MARK not in read(p))]


# ───────────────────────── оглавление и проверка ─────────────────────────

def rebuild_index() -> None:
    txt = read(INDEX_MD) or "# INDEX — карта базы памяти\n"
    manual = txt.split(AUTO_START)[0].rstrip()
    in_manual = {nf(m.group(1).split("/")[-1]) for m in WIKILINK_RE.finditer(manual)}
    groups = {}
    for p in wiki_pages():
        if WIKI_DIR not in p.parents or p in (INDEX_MD, LOG_MD) or JOURNAL_DIR in p.parents or nf(p.stem) in in_manual:
            continue
        folder = p.parent.relative_to(WIKI_DIR).as_posix() if p.parent != WIKI_DIR else "Разное"
        line = oneliner(p)
        groups.setdefault(folder, []).append((p.stem, f"- [[{p.stem}]]" + (f" — {line}" if line else "")))
    order = ["Проекты", "Темы", "Источники", "Уроки"]
    keys = [k for k in order if k in groups] + sorted(k for k in groups if k not in order)
    auto = [AUTO_START, "", "## Все страницы базы (обновляется само)"]
    if not keys:
        auto += ["", "_Пока здесь пусто. Кинь файл в 03_ВХОДЯЩИЕ — после разбора тут появятся страницы._"]
    for k in keys:
        rows = groups[k]
        if k == "Источники":
            rows = sorted(rows, reverse=True)
            more = len(rows) - 40
            rows = rows[:40]
        else:
            more = 0
        auto += ["", f"### {k}"] + [r for _, r in rows]
        if more > 0:
            auto.append(f"- …и ещё {more} — в папке `02_БАЗА_ИИ/Источники/`")
    auto += ["", AUTO_END]
    new = manual + "\n\n" + "\n".join(auto) + "\n"
    if new != txt:
        write(INDEX_MD, new)


def run_lint() -> dict:
    names = set()
    for f in vault_files():
        names.add(nf(f.name))
        if f.suffix.lower() == ".md":
            names.add(nf(f.stem))
    pages = wiki_pages()
    checked = pages + sorted(VAULT_DIR.glob("*.md"))
    inbound = {nf(p.stem): 0 for p in pages}
    broken, empty, placeholders = [], [], []
    bodies = {}
    for p in checked:
        txt = read(p)
        clean = re.sub(r"```.*?```", "", txt, flags=re.S)
        clean = re.sub(r"`[^`\n]*`", "", clean)
        for m in WIKILINK_RE.finditer(clean):
            target = m.group(1).strip().split("/")[-1]
            key = nf(target)
            if key not in names and nf(re.sub(r"\.md$", "", target, flags=re.I)) not in names:
                broken.append((rel(p), target))
            elif key in inbound and key != nf(p.stem):
                inbound[key] += 1
        if p in pages:
            body = strip_front(txt).strip()
            if len(re.sub(r"^#.*$", "", body, flags=re.M).strip()) < 15:
                empty.append(rel(p))
            if HUMAN_DIR in p.parents and re.search(r"\[(впиши|например|модель)", txt):
                placeholders.append(p.stem)
            if WIKI_DIR in p.parents and JOURNAL_DIR not in p.parents and len(body) >= 40:
                bodies.setdefault(hashlib.sha256(text_key(body).encode("utf-8")).hexdigest(), []).append(rel(p))
    by_stem = {}
    for p in pages:
        by_stem.setdefault(nf(p.stem), []).append(rel(p))
    orphans = [rel(p) for p in pages if p not in (INDEX_MD, LOG_MD) and JOURNAL_DIR not in p.parents
               and inbound.get(nf(p.stem), 0) == 0]
    waiting = [p.name for p in INBOX_DIR.iterdir()
               if p.is_file() and p.name not in SKIP_NAMES and not p.name.startswith(".")] if INBOX_DIR.exists() else []
    rep = {
        "checked_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "total_notes": len(pages),
        "broken_links": broken,
        "orphans": orphans,
        "empty_files": empty,
        "duplicates": {k: v for k, v in by_stem.items() if len(v) > 1},
        "same_text": [v for v in bodies.values() if len(v) > 1],
        "placeholders": placeholders,
        "inbox_waiting": waiting,
    }
    L = [f"# Проверка базы — {rep['checked_at']}", "",
         f"- Заметок: **{rep['total_notes']}**",
         f"- Битые ссылки `[[...]]`: **{len(broken)}**",
         f"- Страницы-сироты (на них никто не ссылается): **{len(orphans)}**",
         f"- Пустые заметки: **{len(empty)}**",
         f"- Одинаковые имена файлов: **{len(rep['duplicates'])}**, одинаковый текст: **{len(rep['same_text'])}**",
         f"- Ждут во входящих: **{len(waiting)}**", ""]
    if broken:
        L += ["## Битые ссылки — создать страницу или поправить имя"] + [f"- `{s}` -> `[[{t}]]`" for s, t in broken] + [""]
    if orphans:
        L += ["## Сироты — добавь ссылку из подходящей страницы"] + [f"- `{o}`" for o in orphans] + [""]
    if empty:
        L += ["## Пустые заметки"] + [f"- `{e}`" for e in empty] + [""]
    if rep["duplicates"]:
        L += ["## Одинаковые имена (Obsidian может перепутать)"] + [f"- {', '.join(v)}" for v in rep["duplicates"].values()] + [""]
    if rep["same_text"]:
        L += ["## Одинаковый текст — объединить (старое не удаляй, пометь «устарело»)"] + [f"- {', '.join(v)}" for v in rep["same_text"]] + [""]
    if placeholders:
        L += ["## Шаблоны в 01_МОЁ ещё не заполнены"] + [f"- [[{s}]]" for s in placeholders] + [""]
    if not (broken or orphans or empty or rep["duplicates"] or rep["same_text"]):
        L.append("Всё в порядке: битых ссылок, сирот и дублей нет.")
    L += ["", "Связано с: [[INDEX]]"]
    write(JOURNAL_DIR / "lint_report.md", "\n".join(L) + "\n")
    return rep


def lint_line(rep: dict) -> str:
    return (f"заметок: {rep['total_notes']} | битых ссылок: {len(rep['broken_links'])} | сирот: {len(rep['orphans'])} | "
            f"пустых: {len(rep['empty_files'])} | дублей: {len(rep['duplicates']) + len(rep['same_text'])} | "
            f"во входящих: {len(rep['inbox_waiting'])}")


# ───────────────────────── что делать дальше ─────────────────────────

SUGGEST_PROMPT = """Ты заботливый помощник, который ведёт личную базу знаний человека (AI-Memory).
Ниже: страницы базы, последние записи журнала и итог проверки.
Предложи человеку 3 следующих шага по базе — конкретных и полезных именно ему, каждый одной тёплой фразой на «ты»
(например: «Давай соберём из твоих идей про X план на неделю?»). Опирайся только на то, что видишь, ничего не выдумывай.
Ещё назови 1–2 вопроса, которые стоит исследовать, или источника, которых базе не хватает.
Верни СТРОГО JSON: {{"next_steps": ["...", "...", "..."], "questions": ["..."]}}

СТРАНИЦЫ:
{pages}

ЖУРНАЛ:
{log}

ПРОВЕРКА:
{lint}
"""


def rule_suggestions(rep: dict, stats: dict) -> list:
    out = []
    if rep["placeholders"]:
        out.append(f"Заполни [[{rep['placeholders'][0]}]] — пара строк о себе, и все нейросети начнут отвечать точнее.")
    for _, t in rep["broken_links"][:2]:
        out.append(f"На «{t}» уже ссылаются, а страницы нет. Создать её?")
    if stats.get("voice_waiting"):
        out.append("Голосовые ждут расшифровки — поставь faster-whisper (ранбук, этап 4), и ночью они превратятся в текст.")
    n_ideas = read(IDEAS_MD).count("- [ ]")
    if n_ideas >= 5:
        out.append(f"В [[Идеи]] уже {n_ideas} идей — выбрать одну на эту неделю?")
    if not out:
        out.append("Кинь во входящие одну заметку или выгрузку из чата — ночью разложу по полочкам.")
    return out


def llm_suggestions(cfg: dict, rep: dict) -> tuple:
    log_tail = "\n".join([l for l in read(LOG_MD).splitlines() if l.startswith("## [")][-15:])
    prompt = SUGGEST_PROMPT.format(pages=catalog_text(3000), log=log_tail or "(пусто)", lint=lint_line(rep))
    data = parse_json(llm_generate(cfg, prompt, as_json=True, timeout=600)) or {}
    steps = [clean_line(x, 300) for x in as_list(data.get("next_steps")) if clean_line(x)][:3]
    qs = [clean_line(x, 300) for x in as_list(data.get("questions")) if clean_line(x)][:2]
    return steps, qs


def notify_telegram(env: dict, text: str) -> None:
    """Короткий утренний отчёт в твой Telegram-бот. Включается в scripts/.env: NIGHTLY_TELEGRAM_REPORT=1."""
    if env.get("NIGHTLY_TELEGRAM_REPORT", "0").strip() != "1":
        return
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = env.get("TELEGRAM_ALLOWED_USER_ID", "").split(",")[0].strip()
    if not token or not chat.isdigit():
        log("[i] Отчёт в Telegram включён, но в scripts/.env нет токена или ID — пропускаю.")
        return
    try:
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                     data=json.dumps({"chat_id": int(chat), "text": text[:3900]}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
        log("[OK] Утренний отчёт отправлен в Telegram.")
    except Exception as e:
        log(f"[!] Не удалось отправить отчёт в Telegram: {e}")


# ───────────────────────── запуск ─────────────────────────

def take_lock() -> bool:
    if LOCK_FILE.exists():
        if time.time() - LOCK_FILE.stat().st_mtime < 3 * 3600:
            return False
        LOCK_FILE.unlink(missing_ok=True)
    try:
        with LOCK_FILE.open("x", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except FileExistsError:
        return False
    return True


def run_script(name: str, *args: str) -> None:
    if DRY:
        log(f"  [проба] запустил бы {name} {' '.join(args)}")
        return
    subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT_DIR / name), *args], check=False, **NOWIN)


def nightly(env: dict) -> None:
    cfg = llm_config(env)
    model = llm_label(cfg)
    agent_summary = ""
    stats = {"ingested": 0, "created": 0, "touched": 0, "dupes": 0, "voice_done": 0, "voice_waiting": 0, "errors": 0}
    rep = {"done": [], "about_me": [], "questions": [], "errors": []}
    started = dt.datetime.now()
    log(f"=== AI-Memory: ночной разбор ({started:%Y-%m-%d %H:%M}, модель {model}) ===")

    run_script("sync_vault.py", "--message", "pre-nightly: снимок до ночного разбора")
    battery = on_battery() and not FORCE
    if battery:
        log("[i] Ноутбук работает от батареи — модель и расшифровку не запускаю, только проверка базы.")
        rep["errors"].append("Ноутбук был на батарее: тяжёлую модель не запускал, входящие подождут ночи на зарядке. "
                             "Запустить всё равно: python scripts/nightly_maintenance.py --force")
    else:
        handle_voice(env, stats)

    items = inbox_items()
    model_ok, why = (False, "") if battery else llm_ok(cfg)
    if battery:
        pass
    elif items and not model_ok:
        log(f"[i] Нейросеть не готова ({why}) — разбор пропускаю, {len(items)} файл(ов) подождут до следующей ночи.")
        rep["errors"].append(f"Нейросеть не готова: {why}. Файлов ждут: {len(items)}. Проверка: python scripts/nightly_maintenance.py --check")
    elif not items:
        log("[OK] Во входящих новых файлов нет.")
    elif cfg["engine"] == "agent":
        try:
            agent_summary = agent_night(cfg, items, stats, rep)
        except Exception as e:
            stats["errors"] += 1
            rep["errors"].append(f"Агент: {e}")
            log(f"[!] Агент: {e}")
    elif DRY:
        for it in items:
            log(f"  [проба] разобрал бы {it.name} ({len(split_chunks(read(it)))} част.)")
    else:
        hashes = archived_hashes()
        for it in items:
            log(f"[+] Разбираю {it.name}…")
            try:
                ingest_file(it, cfg, hashes, stats, rep)
            except Exception as e:
                stats["errors"] += 1
                rep["errors"].append(f"`{it.name}`: {e}")
                log(f"[!] {it.name}: {e} — файл остался во входящих, попробую следующей ночью.")

    rebuild_index()
    lint = run_lint()
    log(f"[LINT] {lint_line(lint)}")

    steps = rule_suggestions(lint, stats)
    questions = list(rep["questions"])
    if model_ok and not DRY and cfg["engine"] != "agent":
        try:
            s2, q2 = llm_suggestions(cfg, lint)
            steps = s2 + [s for s in steps if s not in s2]
            questions += q2
        except Exception as e:
            log(f"[i] Советы от модели не получились: {e}")
    steps = steps[:4]

    R = [f"# Ночной разбор — {started:%Y-%m-%d %H:%M}", "",
         f"Модель: `{model}`. Разобрано файлов: **{stats['ingested']}**, новых страниц: **{stats['created']}**, "
         f"задето страниц: **{stats['touched']}**, дублей пропущено: **{stats['dupes']}**, голосовых расшифровано: **{stats['voice_done']}**.", ""]
    if rep["done"]:
        R += ["## Что разобрал"] + [f"- {x}" for x in rep["done"]] + [""]
    if agent_summary:
        R += ["## Что сделал агент", agent_summary, ""]
    R += ["## Проверка базы", f"- {lint_line(lint)}", "- Подробно: [[lint_report]]", ""]
    if rep["about_me"]:
        R += ["## Предлагаю добавить в 01_МОЁ (впиши сам, если согласен — я туда не пишу)"] + [f"- {x}" for x in rep["about_me"]] + [""]
    if questions:
        R += ["## Что стоит уточнить или поискать"] + [f"- {x}" for x in questions[:8]] + [""]
    R += ["## Что можно сделать дальше"] + [f"{i}. {x}" for i, x in enumerate(steps, 1)] + [""]
    if rep["errors"]:
        R += ["## Не получилось"] + [f"- {x}" for x in rep["errors"]] + [""]
    R += ["Связано с: [[INDEX]], [[LOG]]"]
    report_path = JOURNAL_DIR / f"Разбор_{today()}.md"
    old = read(report_path)
    write(report_path, (old.rstrip() + "\n\n---\n\n" if old else "") + "\n".join(R) + "\n")
    append_log("проверка", f"ночь: разобрано {stats['ingested']}, новых страниц {stats['created']}, "
                           f"битых ссылок {len(lint['broken_links'])}, сирот {len(lint['orphans'])}")

    run_script("backup_vault.py")
    run_script("sync_vault.py", "--message",
               f"nightly: разобрано {stats['ingested']}, новых страниц {stats['created']}, битых ссылок {len(lint['broken_links'])}")
    if not DRY:
        tg = [f"Ночной разбор готов. Разобрано: {stats['ingested']}, новых страниц: {stats['created']}, "
              f"битых ссылок: {len(lint['broken_links'])}."]
        plain = [x.replace("[[", "").replace("]]", "") for x in steps]
        tg += ["Что можно сделать дальше:"] + [f"{i}. {x}" for i, x in enumerate(plain, 1)]
        if agent_summary:
            tg += ["", agent_summary[:1500]]
        notify_telegram(env, "\n".join(tg))
    log(f"=== Готово за {int((dt.datetime.now() - started).total_seconds())} с. Отчёт: {rel(report_path)} ===")


def main() -> None:
    global DRY, FORCE
    _fix_console()
    parser = argparse.ArgumentParser(description="Ночной разбор и проверка базы AI-Memory")
    parser.add_argument("--lint-only", action="store_true", help="только проверка и оглавление (без модели, Git и бэкапа)")
    parser.add_argument("--dry-run", action="store_true", help="показать, что будет сделано, ничего не меняя")
    parser.add_argument("--force", action="store_true", help="разбирать, даже если ноутбук работает от батареи")
    parser.add_argument("--check", action="store_true", help="проверить, что выбранная нейросеть отвечает")
    parser.add_argument("--list-models", nargs="?", const="", metavar="ФИЛЬТР", help="показать доступные модели")
    args = parser.parse_args()
    DRY, FORCE = args.dry_run, args.force
    check_vault()
    env = load_env(SCRIPT_DIR / ".env")

    if args.check or args.list_models is not None:
        cfg = llm_config(env)
        print(f"Нейросеть: {llm_label(cfg)} (LLM_ENGINE={cfg['engine']})")
        try:
            if args.list_models is not None:
                ids = list_models(cfg, args.list_models)
                print(f"Моделей: {len(ids)}" + (f" (фильтр «{args.list_models}»)" if args.list_models else ""))
                print("\n".join(ids[:80]) + ("\n…" if len(ids) > 80 else ""))
                return
            ok, why = llm_ok(cfg)
            if not ok:
                raise RuntimeError(why)
            t0 = time.time()
            if cfg["engine"] == "agent":
                snap = protect_snapshot()
                try:
                    ans = run_agent(cfg, "Проверка связи. Ничего не делай с файлами, просто ответь одним тёплым словом.", timeout=300)
                finally:
                    fixed = protect_restore(snap)
                    if fixed:
                        print(f"[!] Агент трогал защищённые файлы — вернул как было: {', '.join(fixed[:8])}")
            else:
                ans = llm_generate(cfg, 'Проверка связи. Ответь JSON: {"ok": true, "слово": "одно тёплое слово"}', as_json=True, timeout=300)
            print(f"[OK] Отвечает за {time.time() - t0:.0f} с: {ans.strip()[:200]}")
        except Exception as e:
            print(f"[!] Не получилось: {e}")
            sys.exit(1)
        return

    if args.lint_only:
        rebuild_index()
        rep = run_lint()
        log(f"[LINT] {lint_line(rep)}", to_file=False)
        log(f"Отчёт: {rel(JOURNAL_DIR / 'lint_report.md')}", to_file=False)
        return

    if not DRY and not take_lock():
        log("[i] Ночной разбор уже идёт (scripts/.nightly.lock). Если это ошибка — удали этот файл.")
        return
    try:
        nightly(env)
    except Exception as e:
        log(f"[!] Ночной разбор упал: {e!r}")
        raise
    finally:
        if not DRY:
            LOCK_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
