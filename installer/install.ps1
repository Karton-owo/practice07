[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\NeuroPulse'),
    [switch]$Silent,
    [switch]$NoLaunch,
    [switch]$NoShortcuts
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Fail([string]$Text) {
    Write-Host ""
    Write-Host "ОШИБКА: $Text" -ForegroundColor Red
    if (-not $Silent) {
        Read-Host "Нажмите Enter, чтобы закрыть" | Out-Null
    }
    exit 1
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$payloadZip = Join-Path $scriptDir 'payload.zip'
$tempDir = $null

if (Test-Path $payloadZip) {
    $tempDir = Join-Path $env:TEMP ('NeuroPulse_' + [guid]::NewGuid().ToString('N'))
    Write-Step "Распаковываю файлы"
    Expand-Archive -Path $payloadZip -DestinationPath $tempDir -Force
    $source = $tempDir
} else {
    # Режим разработки: установщик запускают прямо из папки installer репозитория.
    $source = Split-Path -Parent $scriptDir
}

if (-not (Test-Path (Join-Path $source 'docker-compose.yml'))) {
    Fail "Не найден docker-compose.yml рядом с установщиком."
}

$items = @(
    'app',
    'deploy',
    'migrations',
    'tools',
    'main.py',
    'alembic.ini',
    'docker-compose.yml',
    'Dockerfile',
    '.dockerignore',
    'requirements.txt',
    'README.md'
)

Write-Step "Устанавливаю в $InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

foreach ($item in $items) {
    $src = Join-Path $source $item
    if (-not (Test-Path $src)) {
        Fail "В установщике отсутствует $item"
    }
    $dst = Join-Path $InstallDir $item
    if (Test-Path $dst) {
        Remove-Item -Path $dst -Recurse -Force
    }
    Copy-Item -Path $src -Destination $dst -Recurse -Force
}

foreach ($name in @('launch.ps1', 'neuropulse.ico')) {
    $src = Join-Path $scriptDir $name
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $InstallDir $name) -Force
    }
}

# Фиксированное имя compose-проекта: том с данными один и тот же при
# переустановке и не зависит от того, куда установлен сайт.
$envPath = Join-Path $InstallDir '.env'
if (-not (Test-Path $envPath)) {
    Set-Content -Path $envPath -Value 'COMPOSE_PROJECT_NAME=practice07' -Encoding ASCII
}

New-Item -ItemType Directory -Force -Path (Join-Path $InstallDir 'backups') | Out-Null

if ($tempDir -and (Test-Path $tempDir)) {
    Remove-Item -Path $tempDir -Recurse -Force
}

if (-not $NoShortcuts) {
    Write-Step "Создаю ярлыки"
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $icon = Join-Path $InstallDir 'neuropulse.ico'
    $launch = Join-Path $InstallDir 'launch.ps1'
    $arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$launch`""
    $shell = New-Object -ComObject WScript.Shell

    function New-Shortcut([string]$Path) {
        $shortcut = $shell.CreateShortcut($Path)
        $shortcut.TargetPath = $powershell
        $shortcut.Arguments = $arguments
        $shortcut.WorkingDirectory = $InstallDir
        $shortcut.IconLocation = $icon
        $shortcut.Description = 'Запуск сайта NeuroPulse'
        $shortcut.Save()
    }

    $desktop = [Environment]::GetFolderPath('Desktop')
    $startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
    New-Shortcut (Join-Path $desktop 'NeuroPulse.lnk')
    New-Shortcut (Join-Path $startMenu 'NeuroPulse.lnk')

    # Убираем ярлыки старого имени, чтобы не было двух кнопок.
    foreach ($oldShortcut in @(
        (Join-Path $desktop 'Practice07.lnk'),
        (Join-Path $startMenu 'Practice07.lnk')
    )) {
        if (Test-Path $oldShortcut) {
            Remove-Item -Path $oldShortcut -Force
        }
    }
}

Write-Step "Проверяю Docker"
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker Desktop не найден." -ForegroundColor Yellow
    Write-Host "Сайт работает в Docker, его нужно установить один раз:" -ForegroundColor Yellow
    Write-Host "https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
    if (-not $Silent) {
        $answer = Read-Host "Открыть страницу загрузки сейчас? (Y/n)"
        if ($answer -notmatch '^[nN]') {
            Start-Process 'https://www.docker.com/products/docker-desktop/'
        }
    }
} else {
    docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Docker установлен, но не запущен. Лаунчер запустит его автоматически." -ForegroundColor Yellow
    } else {
        Write-Host "Docker готов." -ForegroundColor Green
    }
}

Write-Host ""
Write-Host "Готово." -ForegroundColor Green
Write-Host "Ярлык NeuroPulse создан на рабочем столе и в меню «Пуск»." -ForegroundColor Green
Write-Host "Первый запуск может занять несколько минут: собирается образ и создаётся база." -ForegroundColor Gray

if (-not $Silent -and -not $NoLaunch) {
    $answer = Read-Host "Запустить сайт сейчас? (Y/n)"
    if ($answer -notmatch '^[nN]') {
        & (Join-Path $InstallDir 'launch.ps1')
    }
} elseif (-not $Silent) {
    Read-Host "Нажмите Enter, чтобы закрыть" | Out-Null
}
