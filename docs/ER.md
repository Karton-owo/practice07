# ER-диаграмма сервиса расчёта стоимости проектов и утилизации

Исходник для draw.io: draw.io -> Arrange (Структура) -> Insert -> Advanced -> Mermaid,
вставить код ниже. Либо отрисовать вручную по этой схеме для отчёта по практике.

```mermaid
erDiagram
    employees ||--o{ rates : "имеет историю ставок"
    employees ||--o{ fact_hours : "списывает часы"
    employees ||--o{ absences : "отсутствует"
    project_class ||--o{ projects : "классифицирует"
    projects ||--o{ fact_hours : "накопляет часы"
    projects ||--o{ allocation_rules : "получает веса"
    projects ||--o{ allocation_rules : "размазывается как общий"
    import_batch ||--o{ stg_fact_hours : "партия сырых строк"

    employees {
        int id PK
        varchar jira_login UK "логин из Jira"
        varchar full_name
        varchar email UK
    }
    rates {
        int id PK
        int employee_id FK
        numeric monthly_salary "оклад, как в листе зп в час"
        numeric norm_hours "норма часов в месяце (168)"
        numeric hourly_rate "GENERATED = salary/norm, не для рук"
        date valid_from
        date valid_to "NULL = действует сейчас"
    }
    project_class {
        int id PK
        varchar name UK "финансы, Сервисы, Прочее..."
    }
    projects {
        int id PK
        varchar name UK
        int class_id FK
        bool is_general "общий проект для аллокации"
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
        date absence_date "одна строка = один день (3НФ)"
    }
    fact_hours {
        int id PK
        int employee_id FK
        int project_id FK
        date work_date "NULL у месячных сводок (лист ПМ)"
        date period "месяц сводки"
        numeric hours_spent
        varchar jira_issue_key
        varchar jira_worklog_id UK "md5 строки = идемпотентный импорт"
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
        text raw_* "всё как TEXT, без догадок pandas"
        char row_hash UK "-> jira_worklog_id"
        bool is_valid
        text error_msg "почему строка отвергнута"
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
