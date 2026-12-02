-- Project: Jira Analytics Service
-- Author: Student (ПМ.07)
-- Date: 2026-12-02
-- Description: Нормализованная схема БД (3НФ) для расчета стоимости проектов и утилизации.
-- Исправления: добавлен production_calendar, absences приведены к 3НФ (строка=день), 
-- UNIQUE в fact_hours защищён от NULL через NOT NULL DEFAULT ''.

-- 1. Включаем необходимое расширение для проверки пересечения периодов времени
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 2. Таблица сотрудников
CREATE TABLE employees (
    id SERIAL PRIMARY KEY,
    jira_login VARCHAR(50) UNIQUE NOT NULL,
    full_name VARCHAR(150) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 3. Таблица почасовых ставок (История изменений)
CREATE TABLE rates (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    rate_per_hour NUMERIC(10, 2) NOT NULL CHECK (rate_per_hour >= 0),
    valid_from DATE NOT NULL,
    valid_to DATE, -- NULL означает "действует до отмены"
    
    -- Защита от накладывающихся периодов действия ставок для одного сотрудника
    CONSTRAINT unique_employee_rate_period EXCLUDE USING gist (
        employee_id WITH =, 
        daterange(valid_from, COALESCE(valid_to, 'infinity')) WITH &&
    )
);

-- 4. Справочник проектов
CREATE TABLE projects (
    id SERIAL PRIMARY KEY,
    name VARCHAR(150) UNIQUE NOT NULL,
    is_general BOOLEAN DEFAULT FALSE -- TRUE, если проект является "общим" для аллокации
);

-- 5. Правила распределения (Аллокация) общих проектов
CREATE TABLE allocation_rules (
    id SERIAL PRIMARY KEY,
    general_project_id INT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target_project_id INT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    weight_coefficient NUMERIC(5, 4) NOT NULL CHECK (weight_coefficient > 0 AND weight_coefficient <= 1),
    CONSTRAINT unique_allocation UNIQUE (general_project_id, target_project_id)
);

-- 6. Производственный календарь (ТЗ п.2.3 - обязательная сущность)
CREATE TABLE production_calendar (
    calendar_date DATE PRIMARY KEY,
    is_working_day BOOLEAN NOT NULL DEFAULT TRUE,
    work_hours NUMERIC(4, 2) NOT NULL DEFAULT 8.00,
    description TEXT
);

CREATE INDEX idx_production_calendar_range ON production_calendar(calendar_date);

-- 7. Учет отсутствий (3НФ: одна строка = один день отсутствия)
-- hours_deducted убраны, так как часы функционально зависят от даты и производственного календаря
CREATE TABLE absences (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    absence_type VARCHAR(20) NOT NULL CHECK (absence_type IN ('vacation', 'sick', 'time_off')),
    absence_date DATE NOT NULL,
    CONSTRAINT unique_employee_absence_date UNIQUE (employee_id, absence_date)
);

-- 8. Фактические списания часов (Данные из Jira)
CREATE TABLE fact_hours (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    project_id INT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    work_date DATE NOT NULL,
    hours_spent NUMERIC(5, 2) NOT NULL CHECK (hours_spent > 0),
    description TEXT,
    -- Защита от NULL-дублей: PostgreSQL считает NULL != NULL, поэтому ставим NOT NULL DEFAULT ''
    jira_issue_key VARCHAR(50) NOT NULL DEFAULT '',
    
    -- Теперь защита от дублирования работает корректно даже при отсутствии ключа задачи
    UNIQUE (employee_id, project_id, work_date, jira_issue_key)
);

-- 9. Индексы для оптимизации будущих отчетов
CREATE INDEX idx_fact_hours_employee_date ON fact_hours(employee_id, work_date);
CREATE INDEX idx_fact_hours_project ON fact_hours(project_id);
CREATE INDEX idx_absences_employee ON absences(employee_id);