FROM python:3.11-slim
WORKDIR /app
# Официальный PyPI по умолчанию: установщик должен работать на любом
# компьютере. При необходимости зеркало переопределяется при сборке:
#   docker compose build --build-arg PIP_INDEX_URL=https://...
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_TIMEOUT=60 \
    PIP_RETRIES=5 \
    PYTHONPATH=/app/app
# ВНИМАНИЕ: compose монтирует корень репозитория в /app, поэтому main.py лежит
# в /app/app/. PYTHONPATH=/app/app делает модуль main импортируемым; при смене
# структуры проекта менять PYTHONPATH и CMD синхронно.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# ВНИМАНИЕ: WORKDIR /app + COPY . . означает, что main.py лежит В КОРНЕ WORKDIR
# (/app/main.py), а не в бандле app/. Поэтому модуль адресуется "main:app".
# Если перенесёшь main.py в app/ и поменяешь volumes — синхронно меняй и этот путь.
EXPOSE 8000
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000","--reload"]