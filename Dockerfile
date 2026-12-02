FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# ВНИМАНИЕ: WORKDIR /app + COPY . . означает, что main.py лежит В КОРНЕ WORKDIR
# (/app/main.py), а не в бандле app/. Поэтому модуль адресуется "main:app".
# Если перенесёшь main.py в app/ и поменяешь volumes — синхронно меняй и этот путь.
EXPOSE 8000
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000","--reload"]