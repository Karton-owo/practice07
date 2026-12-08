FROM python:3.11-slim
WORKDIR /app
ENV PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn \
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