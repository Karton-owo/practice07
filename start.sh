#!/usr/bin/env sh
# Запуск сайта на Linux/macOS. Нужен только Docker (Engine/Desktop) с Compose v2.
set -eu

if ! command -v docker >/dev/null 2>&1; then
    echo "Docker не найден. Установите Docker Desktop / Docker Engine." >&2
    exit 1
fi

if ! docker info >/dev/null 2>&1; then
    echo "Docker не запущен. Запустите его и повторите." >&2
    exit 1
fi

docker compose up -d --build

# Порт берём из .env, если он там задан; иначе стандартный 8080.
PORT=8080
if [ -f .env ]; then
    VALUE=$(grep -E '^[[:space:]]*NGINX_PORT[[:space:]]*=' .env | tail -n 1 | cut -d= -f2 | tr -d '[:space:]' || true)
    if [ -n "$VALUE" ]; then
        PORT="$VALUE"
    fi
fi

echo ""
echo "Готово. Сайт: http://localhost:${PORT}"
echo "Логи приложения: docker compose logs -f app"
