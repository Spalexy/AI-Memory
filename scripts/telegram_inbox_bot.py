#!/usr/bin/env python3
"""
telegram_inbox_bot.py — твой личный Telegram-бот для базы AI-Memory. Чистый Python 3.8+, без сторонних библиотек.

Что умеет:
  - текст, голосовое, фото с подписью, файл -> кладёт в 03_ВХОДЯЩИЕ/, ночью всё разберётся
    (голосовые сразу превращаются в текст, если поставлен faster-whisper — ранбук, этап 4)
  - /status          -> сколько заметок, что ждёт во входящих, какая нейросеть ведёт базу
  - /find <слова>    -> поиск по базе
  - /ask <вопрос>    -> ответ нейросети (локальной или по ключу API, см. LLM_ENGINE в .env) с опорой на твою базу
  - /save            -> сохранить последний ответ /ask обратно в базу (хорошие ответы не теряются в чате)
  - /lint            -> быстрая проверка базы
Слушает только тебя и только в личке: чужих и группы игнорирует. Данные ходят между твоим компьютером,
Telegram и выбранной нейросетью (локальная Ollama никуда их не отправляет). Токен и ID — в scripts/.env.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import nightly_maintenance as core  # noqa: E402  (общие помощники лежат в соседнем файле)

VAULT_DIR = core.VAULT_DIR
INBOX_DIR = core.INBOX_DIR
HUMAN_DIR = core.HUMAN_DIR
STATE_FILE = SCRIPT_DIR / ".bot_state.json"
LAST_ANSWER: dict = {}

HELP = ("Привет! Я твой бот памяти.\n"
        "• Пиши или наговаривай что угодно — положу во «Входящие», ночью всё разложится по полочкам.\n"
        "• Можно кидать фото с подписью и файлы (.md, .txt — например, выгрузку из ChatGPT).\n"
        "• /ask вопрос — спрошу нейросеть с опорой на твою базу\n"
        "• /save — сохраню последний ответ в базу\n"
        "• /find слова — поищу в заметках\n"
        "• /status — как дела у базы\n"
        "• /lint — быстрая проверка базы")


# Программы и скрипты бот не сохраняет: в базе памяти им не место, а открыть такой файл по ошибке — опасно.
BLOCKED_EXT = {".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".pif", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse",
               ".wsf", ".wsh", ".hta", ".lnk", ".url", ".reg", ".cpl", ".msc", ".dll", ".sys", ".jar", ".sh", ".bash",
               ".zsh", ".command", ".app", ".pkg", ".dmg", ".apk", ".xapk", ".deb", ".rpm", ".appimage", ".run",
               ".py", ".pyw", ".iso", ".img", ".vhd", ".vhdx", ".docm", ".xlsm", ".pptm"}
CONFIG_EXIT = 0   # ошибка в настройках: код 0, чтобы автозапуск не перезапускал бота по кругу, пока ты не поправишь .env


def tg_call(token: str, method: str, payload: dict | None = None, timeout: int = 40) -> dict:
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(payload or {}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def tg_reply(token: str, chat_id: int, text: str) -> None:
    for chunk in [text[i:i + 3900] for i in range(0, max(1, len(text)), 3900)]:
        try:
            tg_call(token, "sendMessage", {"chat_id": chat_id, "text": chunk})
        except Exception as e:
            print(f"[!] Не отправилось сообщение: {e}", flush=True)


def tg_download(token: str, file_id: str, dest: Path) -> Path:
    info = tg_call(token, "getFile", {"file_id": file_id})["result"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{token}/{info['file_path']}", timeout=120) as r, \
            dest.open("wb") as f:
        shutil.copyfileobj(r, f)
    return dest


def stamp() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def save_text(text: str, source: str = "Telegram") -> Path:
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    day = dt.date.today().isoformat()
    target = INBOX_DIR / f"{day}_telegram.md"
    if not target.exists():
        target.write_text(f"# Входящие из {source} ({day})\n\n", encoding="utf-8")
    with target.open("a", encoding="utf-8") as f:
        f.write(f"## {dt.datetime.now():%H:%M}\n{text.strip()}\n\n")
    return target


def save_note(stem: str, title: str, attachment: Path | None, text: str) -> Path:
    note = core.unique_path(INBOX_DIR, stem, ".md")
    body = f"# {title}\n\n" + (f"![[{attachment.name}]]\n\n" if attachment else "") + text.strip() + "\n"
    note.write_text(body, encoding="utf-8")
    return note


def handle_voice(token: str, env: dict, file_id: str, ext: str, caption: str) -> str:
    name = f"{stamp()}_голосовое"
    audio = tg_download(token, file_id, INBOX_DIR / f"{name}{ext}")
    text = None
    try:
        res = core.transcribe_audio([audio], env)
        text = (res or {}).get(str(audio)) if res is not None else None
    except Exception as e:
        print(f"[!] Расшифровка не удалась: {e}", flush=True)
    title = f"Голосовая заметка ({dt.date.today().isoformat()})"
    if text:
        save_note(name, title, audio, (caption + "\n\n" if caption else "") + text)
        short = text if len(text) < 300 else text[:300] + "…"
        return f"Записал голосовое во входящие ✍️\nВот что я услышал: «{short}»"
    save_note(name, title, audio, (caption + "\n\n" if caption else "") + core.PENDING_MARK)
    if core.whisper_python() is None:
        return ("Сохранил голосовое во входящие. Чтобы я превращал голос в текст, поставь расшифровку "
                "(ранбук, этап 4) — тогда и это голосовое ночью станет текстом.")
    return "Сохранил голосовое, расшифрую ночью."


def search_vault(query: str, limit: int = 5) -> list:
    tokens = [t.lower() for t in re.findall(r"[A-Za-zА-Яа-яЁё0-9_]{2,}", query)]
    if not tokens:
        return []
    hits = []
    fresh = [p for p in sorted(INBOX_DIR.glob("*.md")) if p.stat().st_size <= core.MAX_FILE_BYTES] if INBOX_DIR.exists() else []
    for p in core.wiki_pages() + fresh:                     # база + свежие, ещё не разобранные заметки
        txt = core.read(p)
        low = txt.lower()
        score = sum(low.count(t) for t in tokens) + sum(3 for t in tokens if t in p.stem.lower())
        if score > 0:
            hits.append((score, p, core.strip_front(txt).strip().replace("\n", " ")[:220]))
    hits.sort(key=lambda x: x[0], reverse=True)
    return hits[:limit]


def chat_config(env: dict):
    """Для быстрых вопросов в боте: выбранная нейросеть, а если ночью базу ведёт агент — локальная модель или API."""
    cfg = core.llm_config(env)
    if cfg["engine"] != "agent":
        return cfg
    for engine in ("ollama", "api"):
        alt = dict(cfg, engine=engine)
        if core.llm_ok(alt)[0]:
            return alt
    return None


def ask_model(cfg: dict, question: str) -> str:
    ctx, used = [], set()
    for name in ("Обо_мне.md", "Правила_и_вкусы.md"):
        p = HUMAN_DIR / name
        if p.exists():
            ctx.append(f"--- {core.rel(p)} ---\n{core.read(p)[:1200]}")
            used.add(p)
    for _, p, _ in search_vault(question, limit=4):
        if p not in used:
            ctx.append(f"--- {core.rel(p)} ---\n{core.read(p)[:1800]}")
    prompt = ("Ты личный помощник, подключённый к базе памяти AI-Memory.\n"
              "Отвечай по-русски, тепло и по делу, коротко. Опирайся на заметки ниже и учитывай, как человек любит общаться.\n"
              "Если в заметках ответа нет — честно скажи и предложи, что записать в базу.\n\n"
              f"ЗАМЕТКИ:\n{core.hide_secrets(chr(10).join(ctx)) or '(в базе пока ничего подходящего)'}\n\nВОПРОС:\n{question}")
    return core.llm_generate(cfg, prompt, timeout=300) or "Модель ответила пустотой. Попробуй спросить иначе."


def status_text(env: dict) -> str:
    night, chat = core.llm_config(env), chat_config(env)
    waiting = [p for p in INBOX_DIR.iterdir() if p.is_file() and p.name not in core.SKIP_NAMES
               and not p.name.startswith(".")] if INBOX_DIR.exists() else []
    return ("База на связи 🙂\n"
            f"• Заметок в базе: {len(core.wiki_pages())}\n"
            f"• Ждут во входящих: {len(waiting)}\n"
            f"• Ночью базу ведёт: {core.llm_label(night)} — {'готово' if core.llm_ok(night)[0] else core.llm_ok(night)[1]}\n"
            f"• Отвечает на /ask: {core.llm_label(chat) if chat else 'никто (нужна Ollama или ключ API)'}\n"
            f"• Расшифровка голосовых: {'включена' if core.whisper_python() else 'не поставлена'}")


def load_offset() -> int:
    try:
        return int(json.loads(STATE_FILE.read_text(encoding="utf-8")).get("offset", 0))
    except Exception:
        return 0


def save_offset(offset: int) -> None:
    try:
        STATE_FILE.write_text(json.dumps({"offset": offset}), encoding="utf-8")
    except OSError:
        pass


def handle(msg: dict, token: str, env: dict) -> str | None:
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    caption = (msg.get("caption") or "").strip()

    if msg.get("voice") or msg.get("audio"):
        v = msg.get("voice") or msg.get("audio")
        ext = Path(v.get("file_name") or "").suffix.lower()
        if ext not in core.AUDIO_EXT:
            ext = ".ogg" if msg.get("voice") else ".mp3"
        return handle_voice(token, env, v["file_id"], ext, caption)
    if msg.get("photo"):
        photo = tg_download(token, msg["photo"][-1]["file_id"], INBOX_DIR / f"{stamp()}_фото.jpg")
        save_note(photo.stem, f"Фото из Telegram ({dt.date.today().isoformat()})", photo, caption)
        return "Сохранил фото во входящие." + ("" if caption else " Без подписи ночью я его просто уберу в архив — "
                                                                 "напиши пару слов, что на нём, и оно попадёт в базу.")
    if msg.get("document"):
        d = msg["document"]
        if d.get("file_size", 0) > 20 * 1024 * 1024:
            return "Файл больше 20 МБ — Telegram не даст его скачать боту. Положи его в 03_ВХОДЯЩИЕ руками."
        raw_name = d.get("file_name") or "файл"
        suffix = Path(raw_name).suffix.lower()
        if suffix in BLOCKED_EXT:
            return (f"Файл {raw_name} не сохраняю: это программа или скрипт, а им в базе памяти не место — "
                    "так безопаснее. Если он правда нужен, положи его в папку руками.")
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
            suffix = ".bin"
        stem = core.safe_name(Path(raw_name).stem) or "файл"
        dest = tg_download(token, d["file_id"], core.unique_path(INBOX_DIR, f"{stamp()}_{stem}", suffix))
        if caption:
            save_text(f"{caption}\n(к файлу [[{dest.name}]])")
        if dest.suffix.lower() in core.TEXT_EXT:
            return f"Файл {raw_name} во входящих. Ночью разберу."
        return (f"Файл {raw_name} сохранил во входящие. Сам я читаю только .md и .txt — "
                "такой файл попроси разобрать агента: «разбери входящие».")
    if not text:
        return "Я понимаю текст, голосовые, фото и файлы. Напиши мысль — положу во входящие."

    cmd = text.split()[0].split("@")[0].lower()
    arg = text[len(text.split()[0]):].strip()
    if cmd in ("/start", "/help"):
        return HELP
    if cmd == "/status":
        return status_text(env)
    if cmd == "/find":
        if not arg:
            return "Напиши, что искать, например: /find обложки"
        hits = search_vault(arg)
        if not hits:
            return f"По «{arg}» пока ничего нет. Может, запишем? Просто пришли мне мысль."
        return "\n".join([f"Нашёл по «{arg}»:"] + [f"• {core.rel(p)}: {snip}…" for _, p, snip in hits])
    if cmd == "/ask":
        if not arg:
            return "Задай вопрос после команды, например: /ask что у меня сейчас в приоритете?"
        cfg = chat_config(env)
        if cfg is None:
            return ("Ночью базу ведёт твой агент, а для быстрых ответов здесь нужна локальная модель (Ollama) "
                    "или ключ API в scripts/.env. Пока могу искать: /find …")
        tg_reply(token, chat_id, f"Думаю ({core.llm_label(cfg)})…")
        try:
            ans = ask_model(cfg, arg)
        except Exception as e:
            return f"Не получилось спросить модель: {e}"
        LAST_ANSWER[chat_id] = (arg, ans)
        return ans + "\n\n(Полезный ответ? /save — сохраню его в базу.)"
    if cmd == "/save":
        if chat_id not in LAST_ANSWER:
            return "Сохранять пока нечего: сначала спроси что-нибудь через /ask."
        q, a = LAST_ANSWER.pop(chat_id)
        note = save_note(f"{stamp()}_ответ", f"Ответ на вопрос: {q[:80]}", None, f"**Вопрос:** {q}\n\n**Ответ:**\n{a}")
        return f"Сохранил ответ во входящие ({note.name}). Ночью он станет страницей базы."
    if cmd == "/lint":
        r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT_DIR / "nightly_maintenance.py"), "--lint-only"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", **core.NOWIN)
        line = next((l for l in r.stdout.splitlines() if l.startswith("[LINT]")), r.stdout.strip()[-500:])
        return f"Проверил базу:\n{line.replace('[LINT] ', '')}\nПодробности — 02_БАЗА_ИИ/Журнал/lint_report.md"
    if cmd.startswith("/"):
        return "Такой команды не знаю. /help — что я умею."
    saved = save_text(text)
    return f"Записал во входящие ✍️ ({saved.name}). Ночью разложу по полочкам."


def main() -> None:
    core._fix_console()
    core.check_vault()
    env = core.load_env(SCRIPT_DIR / ".env")
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    allowed = {int(x) for x in re.findall(r"\d+", env.get("TELEGRAM_ALLOWED_USER_ID", ""))}
    if not token:
        print("[!] Не задан TELEGRAM_BOT_TOKEN в scripts/.env (образец — scripts/.env.example). "
              "Токен выдаёт @BotFather: /newbot.", file=sys.stderr)
        sys.exit(CONFIG_EXIT)
    if not allowed:
        print("[!] Задай свой числовой TELEGRAM_ALLOWED_USER_ID в scripts/.env (его покажет @userinfobot). "
              "Без него бот не запустится — чтобы им не мог пользоваться никто чужой.", file=sys.stderr)
        sys.exit(CONFIG_EXIT)
    while True:
        try:
            me = tg_call(token, "getMe").get("result", {})
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 404):
                print(f"[!] Telegram не принял токен ({e.code}). Проверь TELEGRAM_BOT_TOKEN в scripts/.env.", file=sys.stderr)
                sys.exit(CONFIG_EXIT)
            print(f"[!] Telegram ответил ошибкой {e.code}, повтор через 30 с", flush=True)
        except Exception as e:
            print(f"[!] Пока нет связи с Telegram ({e}), повтор через 30 с", flush=True)
        time.sleep(30)
    print(f"[OK] Бот @{me.get('username', '?')} запущен и слушает только ID {', '.join(map(str, sorted(allowed)))}.", flush=True)

    offset = load_offset()
    while True:
        try:
            res = tg_call(token, "getUpdates", {"offset": offset, "timeout": 30}, timeout=45)
            for upd in res.get("result", []):
                offset = max(offset, upd["update_id"] + 1)
                save_offset(offset)
                msg = upd.get("message") or upd.get("edited_message")
                if not msg:
                    continue
                if msg.get("from", {}).get("id") not in allowed:
                    print(f"[block] Чужое сообщение от ID {msg.get('from', {}).get('id')} — игнорирую.", flush=True)
                    continue
                if msg.get("chat", {}).get("type") != "private":
                    print("[block] Сообщение из группы или канала — бот работает только в личке.", flush=True)
                    continue
                try:
                    answer = handle(msg, token, env)
                except Exception as e:
                    answer = f"Что-то пошло не так: {e}"
                if answer:
                    tg_reply(token, msg["chat"]["id"], answer)
        except KeyboardInterrupt:
            print("\nБот остановлен.", flush=True)
            break
        except Exception as e:
            print(f"[!] Нет связи с Telegram: {e} (повтор через 5 с)", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
