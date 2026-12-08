# Запуск сайта на Windows. Нужен только Docker Desktop.
$ErrorActionPreference = "Stop"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker не найден. Установите Docker Desktop:" -ForegroundColor Red
    Write-Host "https://www.docker.com/products/docker-desktop/" -ForegroundColor Red
    exit 1
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker Desktop не запущен. Запустите его и повторите." -ForegroundColor Red
    exit 1
}

docker compose up -d --build
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

# Порт берём из .env, если он там задан; иначе стандартный 8080.
$port = "8080"
if (Test-Path .env) {
    $line = Get-Content .env |
        Where-Object { $_ -match '^\s*NGINX_PORT\s*=' } |
        Select-Object -First 1
    if ($line) {
        $port = ($line -split '=', 2)[1].Trim()
    }
}

Write-Host ""
Write-Host "Готово. Сайт: http://localhost:$port" -ForegroundColor Green
Write-Host "Логи приложения: docker compose logs -f app"
