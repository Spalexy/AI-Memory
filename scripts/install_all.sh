#!/usr/bin/env bash
# AI-Memory на macOS, Linux и Android (Termux): Git, Python 3, Obsidian, нейросеть для базы
# и (по желанию) агент Hermes и расшифровка голосовых.
#   --engine=ollama (по умолчанию) — Ollama и локальная модель (Qwen, Gemma, Mistral, GPT-OSS — любая из ollama.com/library)
#   --engine=api или --engine=agent — облачная модель по ключу или твой агент по подписке; Ollama не ставится (--with-ollama — поставить)
#
#   bash scripts/install_all.sh qwen3.5:4b
#   bash scripts/install_all.sh --engine=agent
#   bash scripts/install_all.sh qwen3.5:9b --with-hermes --with-whisper
#   bash scripts/install_all.sh --dry-run          # только показать, что будет сделано
set -uo pipefail

MODEL="qwen3.5:4b"; ENGINE="ollama"; WITH_OLLAMA=0; HERMES=0; WHISPER=0; DRY=0
for a in "$@"; do
  case "$a" in
    --engine=ollama|--engine=api|--engine=agent) ENGINE="${a#--engine=}" ;;
    --engine=*) echo "Нейросеть: ollama, api или agent"; exit 1 ;;
    --with-ollama) WITH_OLLAMA=1 ;;
    --with-hermes) HERMES=1 ;;
    --with-whisper) WHISPER=1 ;;
    --dry-run) DRY=1 ;;
    -*) echo "Неизвестный ключ: $a"; exit 1 ;;
    *) MODEL="$a" ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VAULT_DIR="$(dirname "$SCRIPT_DIR")"
OS="$(uname -s)"
TERMUX=0; [[ "${PREFIX:-}" == *com.termux* ]] && TERMUX=1
have() { command -v "$1" >/dev/null 2>&1; }
step() {  # step "что делаю" команда...
  local msg="$1"; shift
  if [[ $DRY == 1 ]]; then echo "[проба] $msg"; else echo "[+] $msg"; "$@" || echo "[!] Шаг не удался: $msg — можно сделать вручную, см. ранбук."; fi
}
SUDO=""; [[ $TERMUX == 0 && $(id -u) != 0 ]] && SUDO="sudo"
NEED_OLLAMA=0; [[ $ENGINE == ollama || $WITH_OLLAMA == 1 ]] && NEED_OLLAMA=1

echo "=== AI-Memory: установка ($([[ $TERMUX == 1 ]] && echo 'Android/Termux' || echo "$OS"), нейросеть $ENGINE$([[ $NEED_OLLAMA == 1 ]] && echo ", модель $MODEL")) ==="
[[ $DRY == 1 ]] && echo "Режим проверки: ничего не ставлю и не меняю, только показываю шаги."

if [[ $TERMUX == 1 ]]; then
  step "Ставлю git и python из репозитория Termux" pkg install -y git python
  [[ $NEED_OLLAMA == 1 ]] && step "Ставлю ollama из репозитория Termux" pkg install -y ollama
  echo "[i] Obsidian на телефоне — приложение из Google Play. Hermes на Android пока ставь на ПК или Mac."
elif [[ "$OS" == "Darwin" ]]; then
  if ! have brew; then                      # Homebrew стоит, но окно агента о нём не знает — найдём сами
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x $b ]] && eval "$("$b" shellenv)" && break; done
  fi
  if ! have brew; then echo "[!] Нужен Homebrew: https://brew.sh — поставь его и запусти скрипт ещё раз."; exit 1; fi
  have git || step "Ставлю Git" brew install git
  have python3 || step "Ставлю Python" brew install python
  [[ -d /Applications/Obsidian.app ]] && echo "[OK] Obsidian уже есть" || step "Ставлю Obsidian" brew install --cask obsidian
  [[ $NEED_OLLAMA == 1 ]] && ! have ollama && step "Ставлю Ollama" brew install ollama
else
  if have apt-get; then
    step "Обновляю список пакетов" $SUDO apt-get update -qq
    for p in git python3 curl; do have $p || step "Ставлю $p" $SUDO apt-get install -y $p; done
    have python3 && ! python3 -c "import venv, ensurepip" >/dev/null 2>&1 && step "Ставлю python3-venv" $SUDO apt-get install -y python3-venv
  elif have dnf; then
    for p in git python3 curl; do have $p || step "Ставлю $p" $SUDO dnf install -y $p; done
  elif have pacman; then
    for p in git python curl; do have $p || step "Ставлю $p" $SUDO pacman -S --noconfirm $p; done
  fi
  if [[ $NEED_OLLAMA == 1 ]] && ! have ollama; then step "Ставлю Ollama официальным установщиком (ollama.com)" sh -c "curl -fsSL https://ollama.com/install.sh | sh"; fi
  if have obsidian || { have flatpak && flatpak info md.obsidian.Obsidian >/dev/null 2>&1; }; then echo "[OK] Obsidian уже есть"
  elif have flatpak && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then step "Ставлю Obsidian через Flatpak" flatpak install -y flathub md.obsidian.Obsidian
  else echo "[i] Obsidian: скачай с https://obsidian.md/download (на сервере без экрана он не нужен — смотри базу с ПК или телефона)."; fi
fi

# Ollama должна работать постоянно
if [[ $NEED_OLLAMA == 0 ]]; then
  echo "[i] Ollama не ставлю: базу ведёт $ENGINE. Нужна локальная модель для бота — добавь --with-ollama."
elif ! curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  if [[ "$OS" == "Darwin" ]]; then step "Запускаю Ollama как службу (сама стартует после перезагрузки)" brew services start ollama
  else step "Запускаю Ollama в фоне" sh -c "nohup ollama serve >/tmp/ollama_ai_memory.log 2>&1 &"; fi
  [[ $DRY == 0 ]] && sleep 4
fi
[[ $NEED_OLLAMA == 1 ]] && have ollama && step "Скачиваю модель $MODEL (несколько минут, зависит от интернета)" ollama pull "$MODEL"

if [[ $HERMES == 1 ]]; then
  if have hermes; then echo "[OK] Hermes уже стоит"
  elif [[ $TERMUX == 1 ]]; then echo "[i] Hermes на Termux пока работает нестабильно (так пишут сами авторы). Поставь его на ПК или Mac."
  else step "Ставлю агента Hermes официальным установщиком (hermes-agent.nousresearch.com)" sh -c "curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"; fi
fi

if [[ $WHISPER == 1 ]]; then
  if [[ $TERMUX == 1 ]]; then echo "[i] Расшифровку голосовых ставь на ПК или Mac — на телефоне она слишком тяжёлая."
  else
    step "Ставлю расшифровку голосовых faster-whisper в scripts/.venv (≈ 0,7 ГБ вместе с моделью)" \
      sh -c "python3 -m venv '$SCRIPT_DIR/.venv' && '$SCRIPT_DIR/.venv/bin/python' -m pip install --upgrade --quiet pip faster-whisper"
  fi
fi

if [[ ! -f "$SCRIPT_DIR/.env" && -f "$SCRIPT_DIR/.env.example" ]]; then
  step "Создаю scripts/.env из образца (нейросеть $ENGINE, модель $MODEL)" \
    python3 -c "import re,sys; t=open(sys.argv[1],encoding='utf-8').read(); t=re.sub(r'(?m)^OLLAMA_MODEL=.*$','OLLAMA_MODEL='+sys.argv[3],t); t=re.sub(r'(?m)^LLM_ENGINE=.*$','LLM_ENGINE='+sys.argv[4],t); open(sys.argv[2],'w',encoding='utf-8').write(t)" \
    "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env" "$MODEL" "$ENGINE"
fi

step "Завожу историю версий (Git)" python3 -X utf8 "$SCRIPT_DIR/sync_vault.py" --init
step "Проверяю базу" python3 -X utf8 "$SCRIPT_DIR/nightly_maintenance.py" --lint-only

echo ""
if [[ $DRY == 1 ]]; then echo "=== Это был только показ. Всё в порядке? Запусти ту же команду без --dry-run ==="; exit 0; fi
echo "=== Готово! ==="
echo "• Открой Obsidian -> «Открыть папку как хранилище» -> выбери папку: $VAULT_DIR"
echo "• Наполни базу: промпт выгрузки — в ПРОМПТЫ_ВЫГРУЗКИ_ИЗ_ИИ.md, ответы клади в 03_ВХОДЯЩИЕ."
[[ $ENGINE != ollama ]] && echo "• Впиши в scripts/.env, какую модель или агента берём (ранбук, этап 1), и проверь: python3 scripts/nightly_maintenance.py --check"
echo "• Ночной разбор на автомат: python3 scripts/setup_schedule.py --install-nightly --hour 2"
[[ $HERMES == 1 ]] && echo "• Hermes: выполни  hermes setup  (подключение к модели — в ранбуке, этап 1)."
exit 0
