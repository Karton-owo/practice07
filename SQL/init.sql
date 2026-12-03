-- Project: Jira Analytics Service
-- Author: Student (ПМ.07)
-- Date: 2026-12-03
-- Description: Нормализованная схема БД (3НФ) для расчета стоимости проектов и утилизации.
-- Изменения 03.12 (по итогам анализа реального экспорта Jira):
--   * rates: вместо ручной часовой ставки храним оклад + норму часов; часовая ставка —
--     вычисляемая колонка (GENERATED), значение не исказится округлением как в Excel (зп/168).
--   * fact_hours: лист ПМ выгружается месячной сводкой без дат, поэтому work_date NULLABLE
--     + period (месяц сводки). CHECK не пустит строку без временной привязки.
--   * jira_worklog_id = md5-хэш значимых колонок строки Excel: повторный импорт того же
--     файла идемпотентен через ON CONFLICT DO NOTHING.
--   * Добавлены staging-таблицы импорта (import_batch, stg_fact_hours) и справочник
--     classes_project (классы проектов из выгрузки).

-- Включаем расширение для проверки пересечения периодов действия ставок
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 2. Таблица сотрудников
CREATE TABLE employees (
    id SERIAL PRIMARY KEY,
    jira_login VARCHAR(50) UNIQUE NOT NULL,
    full_name VARCHAR(150) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- История ставок: храним месячный оклад и норму часов (как в листе "зп в час": зп/168).
-- hourly_rate - вычисляемая колонка: БД считает её сама, руками исказить нельзя,
-- копейки не теряются на промежуточном округлении (деление только один раз при расчете).
CREATE TABLE rates (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    monthly_salary NUMERIC(12, 2) NOT NULL CHECK (monthly_salary >= 0),
    norm_hours NUMERIC(6, 2) NOT NULL DEFAULT 168.00 CHECK (norm_hours > 0),
    hourly_rate NUMERIC(12, 4) GENERATED ALWAYS AS (monthly_salary / norm_hours) STORED,
    valid_from DATE NOT NULL,
    valid_to DATE, 
    -- EXCLUDE gist: у сотрудника не может пересекаться период действия двух ставок
    CONSTRAINT unique_employee_rate_period EXCLUDE USING gist (
        employee_id WITH =, 
        daterange(valid_from, COALESCE(valid_to, 'infinity')) WITH &&
    )
);

-- Классы проектов из выгрузки Jira (финансы, Сервисы, Прочее...): справочник,
-- чтобы не дублировать строку класса в каждой записи проекта (3НФ).
CREATE TABLE project_class (
    id SERIAL PRIMARY KEY,
    name VARCHAR(50) UNIQUE NOT NULL
);

CREATE TABLE projects (
    id SERIAL PRIMARY KEY,
    name VARCHAR(150) UNIQUE NOT NULL,
    class_id INT REFERENCES project_class(id),
    is_general BOOLEAN DEFAULT FALSE 
);

CREATE TABLE allocation_rules (
    id SERIAL PRIMARY KEY,
    general_project_id INT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target_project_id INT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    weight_coefficient NUMERIC(5, 4) NOT NULL CHECK (weight_coefficient > 0 AND weight_coefficient <= 1),
    CONSTRAINT unique_allocation UNIQUE (general_project_id, target_project_id)
);

CREATE TABLE production_calendar (
    calendar_date DATE PRIMARY KEY,
    is_working_day BOOLEAN NOT NULL DEFAULT TRUE,
    work_hours NUMERIC(4, 2) NOT NULL DEFAULT 8.00,
    description TEXT
);

CREATE INDEX idx_production_calendar_range ON production_calendar(calendar_date);

CREATE TABLE absences (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    absence_type VARCHAR(20) NOT NULL CHECK (absence_type IN ('vacation', 'sick', 'time_off')),
    absence_date DATE NOT NULL,
    CONSTRAINT unique_employee_absence_date UNIQUE (employee_id, absence_date)
);

-- Факт списания часов. Два вида строк из выгрузки Марии:
--  * worklog дня (лист "Исполнители"): заполнен work_date;
--  * месячная сводка (лист "ПМ", дат нет): заполнен period = первый день месяца.
CREATE TABLE fact_hours (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    project_id INT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    work_date DATE,
    period DATE, -- для месячных сводок; всегда первый день месяца
    hours_spent NUMERIC(5, 2) NOT NULL CHECK (hours_spent > 0),
    description TEXT,
    jira_issue_key VARCHAR(50) NOT NULL DEFAULT '',
    -- Идемпотентность импорта: md5-хэш значимых полей строки Excel.
    -- Повторная загрузка того же файла не создаёт дублей (ON CONFLICT DO NOTHING).
    jira_worklog_id VARCHAR(32) UNIQUE NOT NULL,
    -- Строка обязана иметь хотя бы одну временную привязку: дату или месяц
    CONSTRAINT fact_hours_has_time CHECK (work_date IS NOT NULL OR period IS NOT NULL)
);

-- ============ STAGING ИМПОРТА EXCEL ============
-- Философия: Excel - только сырье. Сначала всё падает сюда как текст,
-- валидируется, и только валидные строки растились в fact_hours.
-- Так видно ПОЧЕМУ конкретная строка была отвергнута (критерий приёмки).

CREATE TABLE import_batch (
    id SERIAL PRIMARY KEY,
    file_name VARCHAR(255) NOT NULL,
    sheet_name VARCHAR(100) NOT NULL,
    imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    rows_total INT,
    rows_loaded INT,
    rows_rejected INT
);

-- Сырая строка Excel: всё TEXT, потому что pandas не должен "угадывать" типы -
-- парсинг дат и чисел делаем явно и с обработкой ошибок.
CREATE TABLE stg_fact_hours (
    id SERIAL PRIMARY KEY,
    batch_id INT NOT NULL REFERENCES import_batch(id) ON DELETE CASCADE,
    row_num INT NOT NULL,          -- номер строки в Excel для поиска ошибок
    raw_work_date TEXT,
    raw_assignee TEXT,
    raw_role TEXT,
    raw_project TEXT,
    raw_project_class TEXT,
    raw_issue_key TEXT,
    raw_hours TEXT,
    row_hash VARCHAR(32) NOT NULL,    -- тот самый md5 -> станет jira_worklog_id
    is_valid BOOLEAN NOT NULL DEFAULT FALSE,
    error_msg TEXT,
    -- Внутри одного листа дубли хэшей быть не должно: это первый фильтр
    CONSTRAINT unique_stg_row UNIQUE (batch_id, row_hash)
);

-- Индексы под будущие отчеты (стоимость по проектам, утилизация по людям)
CREATE INDEX idx_fact_hours_employee_date ON fact_hours(employee_id, work_date);
CREATE INDEX idx_fact_hours_project ON fact_hours(project_id);
CREATE INDEX idx_fact_hours_period ON fact_hours(period) WHERE work_date IS NULL;
CREATE INDEX idx_absences_employee ON absences(employee_id);
CREATE INDEX idx_stg_batch ON stg_fact_hours(batch_id);
CREATE INDEX idx_stg_valid ON stg_fact_hours(batch_id, is_valid);