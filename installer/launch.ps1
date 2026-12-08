[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$installDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $installDir

try { $Host.UI.RawUI.WindowTitle = 'Practice07' } catch { }

# Одно и то же имя compose-проекта при любом каталоге установки:
# контейнеры и том с данными не дублируются и переживают переустановку.
$env:COMPOSE_PROJECT_NAME = 'practice07'

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Fail([string]$Text) {
    Write-Host ""
    Write-Host "ОШИБКА: $Text" -ForegroundColor Red
    if (-not $NoPause) {
        Read-Host "Нажмите Enter, чтобы закрыть" | Out-Null
    }
    exit 1
}

Write-Host "Practice07 — расчёт стоимости проектов" -ForegroundColor White

Write-Step "Проверяю Docker"
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker Desktop не установлен." -ForegroundColor Yellow
    Write-Host "Скачайте и установите его: https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
    if (-not $NoPause) {
        $answer = Read-Host "Открыть страницу загрузки сейчас? (Y/n)"
        if ($answer -notmatch '^[nN]') {
            Start-Process 'https://www.docker.com/products/docker-desktop/'
        }
    }
    Fail "Без Docker Desktop сайт не запустится."
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Step "Запускаю Docker Desktop"
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path $env:LOCALAPPDATA 'Docker\Docker Desktop.exe')
    )
    $dockerDesktop = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $dockerDesktop) {
        Fail "Не найден Docker Desktop.exe. Запустите Docker Desktop вручную и повторите."
    }

    Start-Process $dockerDesktop | Out-Null
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 5
        docker info *> $null
        if ($LASTEXITCODE -eq 0) {
            $ready = $true
            break
        }
        Write-Host "." -NoNewline
    }
    Write-Host ""
    if (-not $ready) {
        Fail "Docker Desktop не запустился за 5 минут. Запустите его вручную и повторите."
    }
}

Write-Step "Запускаю контейнеры"
docker compose up -d
if ($LASTEXITCODE -ne 0) {
    Fail "docker compose up завершился с ошибкой. Проверьте, что Docker Desktop запущен."
}

Write-Step "Применяю миграции базы данных"
$migrated = $false
for ($i = 0; $i -lt 30; $i++) {
    $running = docker inspect --format '{{.State.Running}}' jira_app 2>$null
    if ($running -eq 'true') {
        docker compose exec -T app alembic upgrade head
        if ($LASTEXITCODE -eq 0) {
            $migrated = $true
            break
        }
    }
    Start-Sleep -Seconds 2
}
if (-not $migrated) {
    Write-Host "Последние строки логов:" -ForegroundColor Yellow
    docker compose logs --tail 30 app
    Fail "Не удалось применить миграции."
}

Write-Step "Жду готовности сайта"
$url = 'http://localhost:8080'
$healthy = $false
for ($i = 0; $i -lt 90; $i++) {
    try {
        $response = Invoke-WebRequest -Uri "$url/health" -UseBasicParsing -TimeoutSec 3
        if ($response.StatusCode -eq 200) {
            $healthy = $true
            break
        }
    } catch { }
    Start-Sleep -Seconds 2
}

if (-not $healthy) {
    Write-Host "Последние строки логов:" -ForegroundColor Yellow
    docker compose logs --tail 30 app
    Fail "Сайт не ответил за 3 минуты."
}

Write-Host ""
Write-Host "Сайт готов: $url" -ForegroundColor Green
if (-not $NoBrowser) {
    Start-Process $url
}
Start-Sleep -Seconds 2
