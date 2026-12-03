"""0002 schema под реальный экспорт Jira (D3)

Эволюция 0001 -> состояние SQL/init.sql от 03.12 (см. шапку init.sql):
  * employees.role                    — роль человека из выгрузки;
  * rates: оклад + норма часов, hourly_rate = GENERATED (SCD-2);
  * project_class + projects.class_id — классы проектов справочником;
  * fact_hours: work_date NULLABLE, period, jira_worklog_id (идемпотентность),
    составной UNIQUE(0001) снят (месячные сводки без work_date ломали его);
  * import_batch, stg_fact_hours, stg_rates — staging импорта.

Миграция написана «на живую базу»: новые колонки добавляются с DEFAULT,
поэтому существующие строки не теряются; на пустой базе те же команды
тривиальны. Для rate_per_hour>0 пересчитываем оклад как ставка*168.

Revision ID: 000000000002
Revises: 000000000001
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '000000000002'
down_revision: Union[str, None] = '000000000001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


UPGRADE_SQL = """
-- 1. employees.role
ALTER TABLE employees
    ADD COLUMN IF NOT EXISTS role VARCHAR(50);

-- 2. rates: salary-based SCD-2
ALTER TABLE rates
    ADD COLUMN IF NOT EXISTS monthly_salary NUMERIC(12,2),
    ADD COLUMN IF NOT EXISTS norm_hours     NUMERIC(6,2) NOT NULL DEFAULT 168.00;

-- пересчёт старой часовой ставки в оклад (rate_per_hour ещё существует в 0001)
UPDATE rates
   SET monthly_salary = round(rate_per_hour * 168, 2)
 WHERE monthly_salary IS NULL AND rate_per_hour IS NOT NULL;

-- страховка: ставок без оклада быть не должно
UPDATE rates SET monthly_salary = 0 WHERE monthly_salary IS NULL;

ALTER TABLE rates
    ALTER COLUMN monthly_salary SET NOT NULL,
    ADD CONSTRAINT rates_monthly_salary_check CHECK (monthly_salary >= 0),
    ADD CONSTRAINT rates_norm_hours_check CHECK (norm_hours > 0);

-- часовая ставка становится вычисляемой
ALTER TABLE rates DROP COLUMN IF EXISTS hourly_rate;
ALTER TABLE rates
    ADD COLUMN hourly_rate NUMERIC(12,4)
        GENERATED ALWAYS AS (monthly_salary / norm_hours) STORED;

ALTER TABLE rates DROP COLUMN IF EXISTS rate_per_hour;

-- 3. классы проектов
CREATE TABLE IF NOT EXISTS project_class (
    id SERIAL PRIMARY KEY,
    name VARCHAR(50) UNIQUE NOT NULL
);

ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS class_id INT REFERENCES project_class(id);

-- 4. fact_hours: сводные строки + идемпотентность импорта
ALTER TABLE fact_hours ALTER COLUMN work_date DROP NOT NULL;
ALTER TABLE fact_hours ADD COLUMN IF NOT EXISTS period DATE;

-- составной UNIQUE из 0001: имя в Postgres обрезается до 63 символов, и на базе,
-- налитой init.sql, оно длиннее, чем на базе из 0001. Снимаем динамически оба варианта.
DO $$
DECLARE r record;
BEGIN
    FOR r IN
        SELECT con.conname
        FROM pg_constraint con
        WHERE con.conrelid = 'fact_hours'::regclass
          AND con.contype = 'u'
          AND con.conname <> 'fact_hours_jira_worklog_id_key'
    LOOP
        EXECUTE format('ALTER TABLE fact_hours DROP CONSTRAINT %I', r.conname);
    END LOOP;
END $$;

ALTER TABLE fact_hours
    ADD COLUMN IF NOT EXISTS jira_worklog_id VARCHAR(32);

UPDATE fact_hours
   SET jira_worklog_id = md5(
           employee_id::text || '|' || project_id::text || '|'
           || coalesce(work_date::text, '') || '|' || jira_issue_key || '|'
           || hours_spent::text)
 WHERE jira_worklog_id IS NULL;

ALTER TABLE fact_hours
    ALTER COLUMN jira_worklog_id SET NOT NULL,
    ALTER COLUMN jira_worklog_id SET DATA TYPE VARCHAR(32) USING jira_worklog_id::varchar(32),
    ADD CONSTRAINT fact_hours_jira_worklog_id_key UNIQUE (jira_worklog_id),
    ADD CONSTRAINT fact_hours_has_time CHECK (work_date IS NOT NULL OR period IS NOT NULL);

CREATE INDEX IF NOT EXISTS idx_fact_hours_period
    ON fact_hours(period) WHERE work_date IS NULL;

-- 5. staging импорта
CREATE TABLE IF NOT EXISTS import_batch (
    id SERIAL PRIMARY KEY,
    file_name VARCHAR(255) NOT NULL,
    sheet_name VARCHAR(100) NOT NULL,
    imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    rows_total INT,
    rows_loaded INT,
    rows_rejected INT
);

CREATE TABLE IF NOT EXISTS stg_fact_hours (
    id SERIAL PRIMARY KEY,
    batch_id INT NOT NULL REFERENCES import_batch(id) ON DELETE CASCADE,
    row_num INT NOT NULL,
    raw_work_date TEXT,
    raw_assignee TEXT,
    raw_role TEXT,
    raw_project TEXT,
    raw_project_class TEXT,
    raw_issue_key TEXT,
    raw_hours TEXT,
    row_hash VARCHAR(32) NOT NULL,
    is_valid BOOLEAN NOT NULL DEFAULT FALSE,
    error_msg TEXT,
    CONSTRAINT unique_stg_row UNIQUE (batch_id, row_hash)
);

CREATE INDEX IF NOT EXISTS idx_stg_batch ON stg_fact_hours(batch_id);
CREATE INDEX IF NOT EXISTS idx_stg_valid ON stg_fact_hours(batch_id, is_valid);

-- лист 'зп в час' (DDL согласован с importer-зоной)
CREATE TABLE IF NOT EXISTS stg_rates (
    id SERIAL PRIMARY KEY,
    batch_id INT NOT NULL REFERENCES import_batch(id) ON DELETE CASCADE,
    row_num INT NOT NULL,
    raw_assignee TEXT,
    raw_role TEXT,
    raw_salary TEXT,
    raw_hourly_cost TEXT,
    row_hash VARCHAR(32) NOT NULL,
    is_valid BOOLEAN NOT NULL DEFAULT FALSE,
    error_msg TEXT,
    CONSTRAINT unique_stg_rate UNIQUE (batch_id, row_hash)
);

CREATE INDEX IF NOT EXISTS idx_stg_rates_batch ON stg_rates(batch_id);
"""

DOWNGRADE_SQL = """
-- откат к состоянию 0001. ВНИМАНИЕ: fact_hours, созданные как месячные сводки
-- (work_date IS NULL), в старой схеме жить не могут и удаляются.
DROP TABLE IF EXISTS stg_rates;
DROP TABLE IF EXISTS stg_fact_hours;
DROP TABLE IF EXISTS import_batch;

ALTER TABLE fact_hours DROP CONSTRAINT IF EXISTS fact_hours_has_time;
ALTER TABLE fact_hours DROP CONSTRAINT IF EXISTS fact_hours_jira_worklog_id_key;
DELETE FROM fact_hours WHERE work_date IS NULL;
ALTER TABLE fact_hours DROP COLUMN IF EXISTS jira_worklog_id;
ALTER TABLE fact_hours DROP COLUMN IF EXISTS period;
ALTER TABLE fact_hours ALTER COLUMN work_date SET NOT NULL;
ALTER TABLE fact_hours
    ADD CONSTRAINT fact_hours_employee_id_project_id_work_d_key
    UNIQUE (employee_id, project_id, work_date, jira_issue_key);

ALTER TABLE projects DROP COLUMN IF EXISTS class_id;
DROP TABLE IF EXISTS project_class;

ALTER TABLE rates DROP COLUMN IF EXISTS hourly_rate;
ALTER TABLE rates ADD COLUMN rate_per_hour NUMERIC(10,2);
UPDATE rates SET rate_per_hour = round(monthly_salary / norm_hours, 2);
ALTER TABLE rates ALTER COLUMN rate_per_hour SET NOT NULL;
ALTER TABLE rates DROP CONSTRAINT IF EXISTS rates_monthly_salary_check;
ALTER TABLE rates DROP CONSTRAINT IF EXISTS rates_norm_hours_check;
ALTER TABLE rates DROP COLUMN IF EXISTS norm_hours;
ALTER TABLE rates DROP COLUMN IF EXISTS monthly_salary;

ALTER TABLE employees DROP COLUMN IF EXISTS role;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
