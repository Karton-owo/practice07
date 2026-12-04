# ER-диаграмма сервиса расчёта стоимости проектов и утилизации

Актуальная схема (соответствует миграции 0002, проверено `alembic check`).
PNG: `docs/ER.png`. Исходник mermaid ниже — можно править и перегенерировать.

```mermaid
erDiagram
    employees ||--o{ rates : "история ставок"
    employees ||--o{ fact_hours : "списывает часы"
    employees ||--o{ absences : "отсутствует"
    project_class ||--o{ projects : "классифицирует"
    projects ||--o{ fact_hours : "накапливает часы"
    projects ||--o{ allocation_rules : "получает веса"
    import_batch ||--o{ stg_fact_hours : "партия строк"
    import_batch ||--o{ stg_rates : "партия ставок"

    employees {
        int id PK
        varchar jira_login UK "логин из Jira"
        varchar full_name
        varchar email UK
        varchar role "роль из выгрузки"
    }
    rates {
        int id PK
        int employee_id FK
        numeric monthly_salary "оклад (лист зп в час)"
        numeric norm_hours "норма часов (168)"
        numeric hourly_rate "GENERATED salary/norm"
        date valid_from
        date valid_to "NULL = действует"
    }
    project_class {
        int id PK
        varchar name UK "финансы, Сервисы..."
    }
    projects {
        int id PK
        varchar name UK
        int class_id FK
        bool is_general "общий проект"
    }
    allocation_rules {
        int id PK
        int general_project_id FK
        int target_project_id FK
        numeric weight_coefficient "веса в сумме = 1"
    }
    production_calendar {
        date calendar_date PK
        bool is_working_day
        numeric work_hours
    }
    absences {
        int id PK
        int employee_id FK
        varchar absence_type "vacation/sick/time_off"
        date absence_date "строка = один день (3NF)"
    }
    fact_hours {
        int id PK
        int employee_id FK
        int project_id FK
        date work_date "NULL у сводок ПМ"
        date period "месяц сводки"
        numeric hours_spent
        varchar jira_issue_key
        varchar jira_worklog_id UK "md5 = идемпотентный импорт"
    }
    import_batch {
        int id PK
        varchar file_name
        varchar sheet_name
        int rows_total
        int rows_loaded
        int rows_rejected
    }
    stg_fact_hours {
        int id PK
        int batch_id FK
        int row_num
        text raw_work_date "всё TEXT"
        text raw_assignee
        text raw_project
        text raw_hours
        varchar row_hash UK "md5 строки"
        bool is_valid
        text error_msg "почему отвергнута"
    }
    stg_rates {
        int id PK
        int batch_id FK
        text raw_assignee
        text raw_salary
        text raw_hourly_cost
        varchar row_hash UK
        bool is_valid
        text error_msg
    }
```

## Ключевые ограничения целостности (что спрашивает комиссия)

| Ограничение | Где | Зачем |
|---|---|---|
| `EXCLUDE USING gist (employee_id, daterange)` | rates | периоды ставок не пересекаются |
| `CHECK (work_date IS NOT NULL OR period IS NOT NULL)` | fact_hours | у факта всегда есть время |
| `UNIQUE (employee_id, absence_date)` | absences | один день отсутствия один раз |
| `UNIQUE jira_worklog_id` | fact_hours | повторный импорт файла не создаёт дублей |
| `GENERATED hourly_rate` | rates | ставку-в-час нельзя вписать/исказить вручную |
| `UNIQUE (batch_id, row_hash)` | stg_* | дубли отсекаются уже на staging |
