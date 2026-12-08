# practice07

Сервис расчёта стоимости проектов и утилизации сотрудников по выгрузкам Jira.

## Установка на Windows

Готовый установщик — `installer/dist/NeuroPulseSetup.exe`. Он раскладывает файлы
в `%LOCALAPPDATA%\Programs\NeuroPulse` и создаёт ярлык **NeuroPulse** на рабочем
столе и в меню «Пуск». По ярлыку запускается Docker, применяются миграции и
открывается сайт `http://localhost:8080`.

На компьютере должен быть установлен **Docker Desktop**; Python, PostgreSQL,
Excel и pgAdmin не нужны. Первый запуск требует интернета: Docker скачивает
образы и зависимости. База хранится в томе `practice07_pgdata` и переживает
переустановку.

Пересобрать установщик после изменений:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\installer\build_setup.ps1
```

Подробности — `installer/README.md`.

## База данных: PostgreSQL

### Целостность обеспечивается на уровне БД, а не приложения

Все проверки (даты, часы, диапазоны ставок) висят в самой схеме — данные,
пропущенные приложением, живут годами, и ловить их должен PostgreSQL.

- `rates`: `EXCLUDE USING gist (employee_id, daterange)` — периоды действия двух
  ставок одного сотрудника физически не могут пересечься; `GENERATED hourly_rate`
  — часовую ставку нельзя вписать или округлить руками: БД считает
  `monthly_salary / norm_hours` сама и сходится с Excel-формулой зп/168 до копейки.
- `fact_hours`: `CHECK (work_date IS NOT NULL OR period IS NOT NULL)` — у любой
  записи о часах обязано быть время: либо дата (worklog дня), либо месяц (сводка ПМ).
  `UNIQUE jira_worklog_id` (md5 строки выгрузки) — повторный импорт одного файла
  идемпотентен, дубли отсекает БД через `ON CONFLICT DO NOTHING`, а не цикл в Python.
- `fact_hours` (миграция 0003): `period_is_month_start` — период сводки всегда первое
  число месяца; `work_date_matches_period` — если проставлены и дата, и период, они
  обязаны быть про один месяц.
- `allocation_rules`: `no_self_allocation` — общий проект нельзя размазать на самого
  себя; веса задаются справочником `allocation_rules` (в сумме = 1 на проект).
- `absences`: одна строка = один день отсутствия (`UNIQUE (employee_id, absence_date)`);
  часы отсутствия не хранятся — они зависят от производственного календаря
  (`production_calendar`) и вычисляются по нему (3НФ).
- Нормализация (3НФ): классы проектов (`project_class`), справочник ставок, факты
  часов и партии загрузок (`import_batch`) разнесены; ни одна строка выгрузки не
  дублирует атрибуты другой сущности.
- Импорт Excel: сырые строки падают в staging-таблицы (`stg_fact_hours`, `stg_rates`)
  как текст с полями `is_valid` и `error_msg` — ни одна отвергнутая строка не исчезает
  молча. Валидация и перенос в нормализованные таблицы — два независимых шага;
  повторный импорт того же файла не создаёт второй копии данных.
- Расчёты (стоимость проекта, утилизация) — SQL-представления с JOIN по датам
  действия ставок: логика живёт рядом с данными, а не считается построчно в Python.

### Схема

Живой источник схемы — миграции Alembic (`migrations/versions/`),
`SQL/init.sql` — только справочник. Актуальная схема: `docs/ER.png`
(исходник — `docs/ER.md`).

Чистый разворот:

```
docker compose down -v
docker compose up -d
docker compose exec app alembic upgrade head
```

### Бэкап и восстановление

Живой источник данных — том `pgdata`. Бэкап делает отдельный сервис `backup`
(`docker compose up -d`): `tools/backup_db.sh` кладёт `pg_dump -Fc` в
`./backups/jira_analytics_YYYYMMDD_HHMMSS.dump` и раз в сутки удаляет дампы
старше 7 дней (retention). Дамп в custom-формате, поэтому восстанавливается
через `pg_restore`.

Ручной бэкап (entrypoint сервиса приводит файл к LF, затем запускает):

```
docker compose run --rm backup -c "tr -d '\r' < /usr/local/bin/backup_db.sh > /tmp/backup_db.sh && sh /tmp/backup_db.sh"
```

Проверка восстановления — всегда в отдельную БД, не поверх рабочей:

```
docker compose exec db createdb -U app jira_analytics_restore
docker compose run --rm --entrypoint pg_restore backup \
  -d jira_analytics_restore --no-owner /backups/jira_analytics_YYYYMMDD_HHMMSS.dump
docker compose exec db psql -U app -d jira_analytics_restore -c "SELECT count(*) FROM fact_hours;"
```

## Импорт данных

`Excel -> stg_* (текст + md5-хэш) -> валидация -> fact_hours/rates`.
Подробнее о дублях ноябрьской выгрузки: `docs/IMPORT_NOTES.md`.

Импорт из веб-формы сам пополняет справочник `employees` из листов файла
(«Исполнители», «ПМ» и «зп в час»), поэтому на чистой БД первый импорт
работает без ручного `python -m app.seed`.

### Замена прошлого импорта

На главной странице включена галочка «Заменить данные прошлого импорта».
Если она стоит, перед импортом очищаются `fact_hours`, `rates`, `absences`,
`allocation_rules`, `projects`, `employees`, `import_batch` и staging — отчёты
«Траты по проектам» и «Утилизация» считаются только по новому файлу.
`production_calendar` и `project_class` сохраняются. Перед очисткой файл
проверяется (листы и обязательные колонки), чтобы битый файл не оставил
пустую БД. Снимите галочку, если нужно накопить несколько файлов.

## Nginx (reverse-proxy)

Наружу смотрит только nginx, приложение — во внутренней сети compose:

- `http://localhost:8080` — точка входа для пользователей (форма, отчёты, API);
- `http://localhost:8000` — приложение напрямую, оставлено для отладки.

Конфиг — `deploy/nginx.conf`: `client_max_body_size 25m` (выгрузки Jira) и
таймауты 300 с (импорт 2–3 тыс. строк дольше дефолтных 60 с). Проверка:

```
curl localhost:8080/health
```

## Выгрузка справочников в Nextcloud

На главной странице есть блок «Выгрузка справочников в облако». Пользователь
вводит логин и пароль Nextcloud (при включённой 2FA — **пароль приложения**)
и нажимает «Загрузить в облако». Пароль используется только для Basic Auth
в текущем запросе и нигде не сохраняется.

По WebDAV в папку `/PMO Calculator` отправляются три отдельных XLSX:

- `Справочник_отсутствий.xlsx` — сотрудник, тип, дата;
- `Соответствие_общих_проектов.xlsx` — общий проект, целевой проект, вес;
- `Справочник_ЗП.xlsx` — история ставок: оклад, норма, ставка в час, период.

Если общая папка подключена у пользователя под другим путём, его можно
поправить в поле «Папка в облаке». Адрес сервера переопределяется переменной
окружения `NEXTCLOUD_URL` (по умолчанию `https://nextcloud.neuro.net`).

## Ход практики и проверка статуса

Чек-лист задач и владельцев — `docs/STATUS.md` (единая точка правды).
Проверка «заявлено vs реально» (БД, API, файлы) — перед каждым push:

```
docker compose exec app python -m tools.check_status
docker compose exec app python -m tools.check_status --tests
```

Каждый push в `feature/db-schema` дополнительно прогоняет тесты в GitHub
Actions (`.github/workflows/ci.yml`).
