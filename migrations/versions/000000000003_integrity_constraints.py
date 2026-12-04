"""
Миграция 0003: усиление целостности схемы (добавляет CHECK-констрейнты).

Контекст: аудит данных 04.12 показал, что fact_hours_has_time работает,
но схема допускает бессмысленные строки: period не первого числа,
work_date и period про разные месяцы, аллокация проекта на самого себя.

Все констрейнты добавлены через NOT VALID + VALIDATE: блокировка на
проверку существующих 2372 строк минимальна, новые строки проверяются сразу.
"""
from alembic import op

revision = "000000000003"
down_revision = "000000000002"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
-- period сводки всегда начало месяца
ALTER TABLE fact_hours DROP CONSTRAINT IF EXISTS period_is_month_start;
ALTER TABLE fact_hours
    ADD CONSTRAINT period_is_month_start
    CHECK (period IS NULL OR EXTRACT(day FROM period) = 1) NOT VALID;
ALTER TABLE fact_hours VALIDATE CONSTRAINT period_is_month_start;

-- если проставлены и work_date, и period - они про один месяц
ALTER TABLE fact_hours DROP CONSTRAINT IF EXISTS work_date_matches_period;
ALTER TABLE fact_hours
    ADD CONSTRAINT work_date_matches_period
    CHECK (work_date IS NULL OR period IS NULL
           OR to_char(work_date, 'YYYY-MM') = to_char(period, 'YYYY-MM')) NOT VALID;
ALTER TABLE fact_hours VALIDATE CONSTRAINT work_date_matches_period;

-- общий проект нельзя размазать на самого себя
ALTER TABLE allocation_rules DROP CONSTRAINT IF EXISTS no_self_allocation;
ALTER TABLE allocation_rules
    ADD CONSTRAINT no_self_allocation
    CHECK (general_project_id <> target_project_id) NOT VALID;
ALTER TABLE allocation_rules VALIDATE CONSTRAINT no_self_allocation;

-- рабочие часы не могут быть отрицательными
ALTER TABLE production_calendar DROP CONSTRAINT IF EXISTS work_hours_non_negative;
ALTER TABLE production_calendar
    ADD CONSTRAINT work_hours_non_negative
    CHECK (work_hours >= 0) NOT VALID;
ALTER TABLE production_calendar VALIDATE CONSTRAINT work_hours_non_negative;
"""

DOWNGRADE_SQL = """
ALTER TABLE fact_hours DROP CONSTRAINT IF EXISTS period_is_month_start;
ALTER TABLE fact_hours DROP CONSTRAINT IF EXISTS work_date_matches_period;
ALTER TABLE allocation_rules DROP CONSTRAINT IF EXISTS no_self_allocation;
ALTER TABLE production_calendar DROP CONSTRAINT IF EXISTS work_hours_non_negative;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
