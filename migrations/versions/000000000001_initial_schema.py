"""initial schema

Первая ревизия переносит схему из SQL/init.sql без изменений (схема уже
налита на живой volume, поэтому база помечается через `alembic stamp head`,
а upgrade() на ней не выполняется). SQL пишется raw-ом, а не op.create_table,
намеренно: EXCLUDE USING gist и CREATE EXTENSION alembic-операциями
не выражаются, а симметрия upgrade/downgrade важнее красоты.

Revision ID: 000000000001
Revises:
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '000000000001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


UPGRADE_SQL = """
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE employees (
    id SERIAL PRIMARY KEY,
    jira_login VARCHAR(50) UNIQUE NOT NULL,
    full_name VARCHAR(150) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE rates (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    rate_per_hour NUMERIC(10, 2) NOT NULL CHECK (rate_per_hour >= 0),
    valid_from DATE NOT NULL,
    valid_to DATE,
    CONSTRAINT unique_employee_rate_period EXCLUDE USING gist (
        employee_id WITH =,
        daterange(valid_from, COALESCE(valid_to, 'infinity')) WITH &&
    )
);

CREATE TABLE projects (
    id SERIAL PRIMARY KEY,
    name VARCHAR(150) UNIQUE NOT NULL,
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

CREATE TABLE fact_hours (
    id SERIAL PRIMARY KEY,
    employee_id INT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    project_id INT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    work_date DATE NOT NULL,
    hours_spent NUMERIC(5, 2) NOT NULL CHECK (hours_spent > 0),
    description TEXT,
    jira_issue_key VARCHAR(50) NOT NULL DEFAULT '',
    UNIQUE (employee_id, project_id, work_date, jira_issue_key)
);

CREATE INDEX idx_fact_hours_employee_date ON fact_hours(employee_id, work_date);
CREATE INDEX idx_fact_hours_project ON fact_hours(project_id);
CREATE INDEX idx_absences_employee ON absences(employee_id);
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS fact_hours;
DROP TABLE IF EXISTS absences;
DROP TABLE IF EXISTS production_calendar;
DROP TABLE IF EXISTS allocation_rules;
DROP TABLE IF EXISTS projects;
DROP TABLE IF EXISTS rates;
DROP TABLE IF EXISTS employees;
DROP EXTENSION IF EXISTS btree_gist;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
