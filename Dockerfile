FROM python:3.11-slim

WORKDIR /app

# Зеркало PyPI можно переопределить при сборке:
#   docker compose build --build-arg PIP_INDEX_URL=...
ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_TIMEOUT=60 \
    PIP_RETRIES=5 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app:/app/app

# Зависимости ставятся в образ: на хосте Python/pandas/openpyxl не нужны.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

# Миграции запускаются в docker-compose.yml перед uvicorn (на чистой машине
# схема создаётся автоматически). Здесь — только запуск приложения.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
