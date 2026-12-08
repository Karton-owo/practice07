# Установщик NeuroPulse

Установщик раскладывает файлы сайта в
`%LOCALAPPDATA%\Programs\NeuroPulse`, создаёт ярлык **NeuroPulse** на рабочем
столе и в меню «Пуск». По ярлыку запускается Docker, применяются миграции и
открывается браузер с сайтом `http://localhost:8080`.

## Что нужно на компьютере

- Windows 10/11;
- Docker Desktop (установщик проверит наличие и предложит скачать);
- интернет при первом запуске — Docker скачает образы, Python-зависимости и
  базовый образ PostgreSQL.

Python, PostgreSQL, Excel, pandas и pgAdmin на компьютере не нужны — всё
работает внутри контейнеров.

## Сборка установщика

Из корня репозитория:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\installer\build_setup.ps1
```

Готовый файл: `installer\dist\NeuroPulseSetup.exe`.

Скрипт сам создаёт `installer\neuropulse.ico`, собирает `payload.zip` из
`app/`, `migrations/`, `tools/`, `deploy/`, compose-файлов и упаковывает всё
через встроенный в Windows IExpress.

## Установка

1. Запустить `NeuroPulseSetup.exe`.
2. Дождаться сообщения «Готово».
3. Нажать «Да» на вопрос «Запустить сайт сейчас?» или потом кликнуть ярлык
   **NeuroPulse** на рабочем столе.

Повторный запуск установщика обновляет файлы, но не удаляет базу: она живёт в
Docker-томе `practice07_pgdata`.

## Ручной запуск и проверка

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\NeuroPulse\launch.ps1"
```

Лаунчер умеет:

- запускать Docker Desktop, если он установлен, но не запущен;
- поднимать контейнеры `docker compose up -d`;
- применять миграции Alembic;
- ждать ответа `/health` и открывать сайт в браузере.

## Удаление

```powershell
cd "$env:LOCALAPPDATA\Programs\NeuroPulse"
docker compose down -v
cd $env:TEMP
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\Programs\NeuroPulse"
Remove-Item "$([Environment]::GetFolderPath('Desktop'))\NeuroPulse.lnk"
Remove-Item "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\NeuroPulse.lnk"
```

`docker compose down -v` удаляет и том с данными. Если данные нужны, сначала
сделайте дамп из `backups/`.

## Ограничения

- Установщик не подписан электронной подписью, поэтому SmartScreen может
  показать предупреждение «Неизвестный издатель» — это ожидаемо.
- Docker Desktop должен быть установлен; автоматическая установка Docker не
  выполняется, установщик только открывает страницу загрузки.
