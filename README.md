# practice07

Сервис расчёта стоимости проектов и утилизации сотрудников по выгрузкам Jira.

## Быстрый старт (любой компьютер)

Единственное требование — **Docker Desktop** (Windows/macOS) или Docker Engine
с Compose v2 (Linux). Python, PostgreSQL, nginx, pandas и Excel на хосте не
нужны: всё работает внутри контейнеров.

```bash
docker compose up -d --build
```

Откройте **http://localhost:8080**. При первом запуске база создаётся сама:
сервис `app` перед стартом применяет миграции Alembic.

- Остановить: `docker compose down`
- Удалить данные и начать с нуля: `docker compose down -v`
- Логи: `docker compose logs -f app`

На Windows можно запустить `start.ps1`, на Linux/macOS — `sh start.sh`.
Если порты 8080/8000/5433 заняты, скопируйте `.env.example` в `.env` и
поменяйте `NGINX_PORT` / `APP_PORT` / `DB_PORT`.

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
docker compose up -d --build
```

Миграции применяются автоматически при старте `app`; отдельный
`docker compose exec app alembic upgrade head` больше не нужен (команда
остаётся для ручного запуска).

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

### Перенос данных на другой компьютер

Код и схема переносятся вместе с репозиторием, а данные живут в томе `pgdata`
и автоматически не переезжают. Два способа:

1. **Через веб-форму** — на новом компьютере открыть сайт и загрузить XLSX
   (сотрудники и проекты создадутся из файла).
2. **Через дамп** — скопировать файл из `./backups` на новый компьютер и
   восстановить его контейнерным `pg_restore` (PostgreSQL на хосте не нужен):

```
docker compose stop app nginx
docker compose cp backups/jira_analytics_YYYYMMDD_HHMMSS.dump db:/tmp/restore.dump
docker compose exec db pg_restore -U app -d jira_analytics --clean --if-exists --no-owner /tmp/restore.dump
docker compose exec db rm /tmp/restore.dump
docker compose start app nginx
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

- `http://localhost:8080` (или `NGINX_PORT` из `.env`) — точка входа для
  пользователей (форма, отчёты, API);
- `http://localhost:8000` (или `APP_PORT`) — приложение напрямую, для отладки.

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
