<#
.SYNOPSIS
  AI-Memory на Windows: Git, Python, Obsidian, нейросеть для базы и (по желанию) агент Hermes и расшифровка голосовых.
  -Engine ollama (по умолчанию) — ставит Ollama и локальную модель (Qwen, Gemma, Mistral, GPT-OSS — любую из ollama.com/library).
  -Engine api или agent — базу ведёт облачная модель по ключу или твой агент по подписке; Ollama не ставится (добавь -WithOllama, если нужна).
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install_all.ps1 -Model qwen3.5:4b
  powershell -ExecutionPolicy Bypass -File scripts\install_all.ps1 -Engine agent
  powershell -ExecutionPolicy Bypass -File scripts\install_all.ps1 -Model qwen3.5:9b -WithHermes -WithWhisper
  powershell -ExecutionPolicy Bypass -File scripts\install_all.ps1 -DryRun     # только показать, что будет сделано
#>
param(
    [ValidateSet("ollama", "api", "agent")][string]$Engine = "ollama",
    [string]$Model = "qwen3.5:4b",
    [switch]$WithOllama,
    [switch]$WithHermes,
    [switch]$WithWhisper,
    [switch]$SkipObsidian,
    [switch]$SkipModelPull,
    [switch]$DryRun
)

$ErrorActionPreference = "Continue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$ScriptDir = $PSScriptRoot
$VaultDir = Split-Path -Parent $ScriptDir
function Say($text, $color = "Gray") { Write-Host $text -ForegroundColor $color }
function Do-Step($text, [scriptblock]$action) {
    if ($DryRun) { Say "[проба] $text" "DarkYellow" } else { Say "[+] $text" "Cyan"; & $action }
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Get-RealPython {
    foreach ($c in @("python", "py")) {
        if (Get-Command $c -ErrorAction SilentlyContinue) {
            $args3 = @(); if ($c -eq "py") { $args3 = @("-3") }
            $ok = & $c @args3 -c "import sys; print(sys.version_info >= (3, 8))" 2>$null
            if ($ok -eq "True") { return $c }       # заглушка из Microsoft Store сюда не пройдёт
        }
    }
    return $null
}
function Ensure-App($check, $wingetId, $name) {
    if (& $check) { Say "[OK] $name уже есть" "Green"; return }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Say "[!] Нет winget. Поставь $name вручную с официального сайта и запусти скрипт ещё раз." "Yellow"; return
    }
    Do-Step "Ставлю $name (winget install $wingetId)" {
        winget install --id $wingetId -e --accept-package-agreements --accept-source-agreements
        Refresh-Path
    }
}

$NeedOllama = ($Engine -eq "ollama") -or $WithOllama
Say "=== AI-Memory: установка на Windows (нейросеть: $Engine$(if ($NeedOllama) { ", модель $Model" })) ===" "Cyan"
if ($DryRun) { Say "Режим проверки: ничего не ставлю и не меняю, только показываю шаги." "DarkYellow" }

Ensure-App { [bool](Get-Command git -ErrorAction SilentlyContinue) } "Git.Git" "Git"
Ensure-App { [bool](Get-RealPython) } "Python.Python.3.12" "Python 3"
if (-not $SkipObsidian) {
    Ensure-App { (Test-Path "$env:LOCALAPPDATA\Programs\obsidian\Obsidian.exe") -or (Test-Path "$env:ProgramFiles\Obsidian\Obsidian.exe") } "Obsidian.Obsidian" "Obsidian"
}
if ($NeedOllama) { Ensure-App { [bool](Get-Command ollama -ErrorAction SilentlyContinue) } "Ollama.Ollama" "Ollama" }
else { Say "[i] Ollama не ставлю: базу ведёт $Engine. Нужна локальная модель для бота — добавь -WithOllama." }
Refresh-Path

if (-not $NeedOllama) {
} elseif (Get-Command ollama -ErrorAction SilentlyContinue) {
    $running = $false
    try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 | Out-Null; $running = $true } catch {}
    if (-not $running) { Do-Step "Запускаю Ollama в фоне" { Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden; Start-Sleep -Seconds 4 } }
    if (-not $SkipModelPull) { Do-Step "Скачиваю модель $Model (несколько минут, зависит от интернета)" { ollama pull $Model } }
} elseif ($DryRun) {
    Say "[проба] Запущу Ollama и скачаю модель $Model" "DarkYellow"
} else {
    Say "[!] Ollama поставилась, но терминал её пока не видит. Закрой окно, открой новое и выполни: ollama pull $Model" "Yellow"
}

$py = Get-RealPython
if (-not $py -and -not $DryRun) { Say "[!] Python пока не виден в этом окне. Открой новое окно терминала и запусти скрипт ещё раз." "Yellow"; exit 1 }
$pyArgs = @(); if ($py -eq "py") { $pyArgs = @("-3") }

if ($WithHermes) {
    if (Get-Command hermes -ErrorAction SilentlyContinue) { Say "[OK] Hermes уже стоит" "Green" }
    else { Do-Step "Ставлю агента Hermes официальным установщиком (hermes-agent.nousresearch.com)" { Invoke-Expression (Invoke-RestMethod https://hermes-agent.nousresearch.com/install.ps1) } }
}

if ($WithWhisper) {
    $venv = Join-Path $ScriptDir ".venv"
    Do-Step "Ставлю расшифровку голосовых faster-whisper в scripts\.venv (≈ 0,7 ГБ вместе с моделью)" {
        & $py @pyArgs -m venv $venv
        & (Join-Path $venv "Scripts\python.exe") -m pip install --upgrade --quiet pip faster-whisper
    }
}

$envFile = Join-Path $ScriptDir ".env"
$envExample = Join-Path $ScriptDir ".env.example"
if (-not (Test-Path $envFile) -and (Test-Path $envExample)) {
    Do-Step "Создаю scripts\.env из образца (нейросеть $Engine, модель $Model)" {
        $text = (Get-Content $envExample -Raw -Encoding UTF8) -replace "(?m)^OLLAMA_MODEL=.*$", "OLLAMA_MODEL=$Model"
        $text = $text -replace "(?m)^LLM_ENGINE=.*$", "LLM_ENGINE=$Engine"
        [IO.File]::WriteAllText($envFile, $text, (New-Object Text.UTF8Encoding $false))
    }
}

Do-Step "Завожу историю версий (Git) и проверяю базу" {
    & $py @pyArgs -X utf8 (Join-Path $ScriptDir "sync_vault.py") --init
    & $py @pyArgs -X utf8 (Join-Path $ScriptDir "nightly_maintenance.py") --lint-only
}

Say ""
if ($DryRun) { Say "=== Это был только показ. Всё в порядке? Запусти ту же команду без -DryRun ===" "DarkYellow"; exit 0 }
Say "=== Готово! ===" "Green"
Say "• Открой Obsidian -> «Открыть папку как хранилище» -> выбери папку: $VaultDir"
Say "• Наполни базу: промпт выгрузки — в ПРОМПТЫ_ВЫГРУЗКИ_ИЗ_ИИ.md, ответы клади в 03_ВХОДЯЩИЕ."
if ($Engine -ne "ollama") { Say "• Впиши в scripts\.env, какую модель или агента берём (ранбук, этап 1), и проверь: $py scripts\nightly_maintenance.py --check" }
Say "• Ночной разбор на автомат: $py -X utf8 scripts\setup_schedule.py --install-nightly --hour 2"
if ($WithHermes) { Say "• Hermes: в новом окне выполни  hermes setup  (подключение к модели — в ранбуке, этап 1)." }
