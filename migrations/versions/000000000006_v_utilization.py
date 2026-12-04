"""v_utilization

Revision ID: 000000000006
Revises: 000000000005
Create Date: 2026-12-04

Месяц считаем как date_trunc('month', COALESCE(work_date, period)):
period заполнен только у ПМ-сводок, у worklog-строк он NULL по проекту,
поэтому фильтр "period IS NOT NULL" терял 19 сотрудников из 26 работавших.
from_pm_summary = True, если в месяц попали только ПМ-строки (без дат) -
это оценка ПМ "отработал норму", а не честная утилизация по часам.
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "000000000006"
down_revision = "000000000005"
branch_labels = None
depends_on = None

def upgrade():
    # TODO: norm_hours сотрудника появится, когда Крис доделает ставки;
    # пока норма 168 константой - тот же смысл, что в rates.norm_hours по умолчанию.
    op.execute("""
        CREATE OR REPLACE VIEW v_utilization AS
        SELECT e.id            AS employee_id,
               e.full_name,
               date_trunc('month', COALESCE(f.work_date, f.period))::date AS period,
               sum(f.hours_spent)                          AS hours,
               168.0                                        AS norm_hours,
               round(sum(f.hours_spent) / 168.0 * 100, 1)   AS utilization_pct,
               bool_or(f.work_date IS NULL)                 AS from_pm_summary
        FROM fact_hours f
        JOIN employees e ON e.id = f.employee_id
        GROUP BY e.id, e.full_name, 3;
    """)

def downgrade():
    op.execute("DROP VIEW IF EXISTS v_utilization;")
