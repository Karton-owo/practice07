"""v_utilization v2: календарная норма, отсутствия, без двойного счёта

Revision ID: 000000000007
Revises: 000000000006
Create Date: 2026-12-04

Что не так с v2 (0006) и чинит эта миграция:

1. Двойной счёт. У Kalashova за ноябрь 27.49 ч worklog + 168.01 ч ПМ-сводки,
   и сумма 195.5 ч (=116%) физически невозможна: ПМ-сводка - это и есть
   «отработал норму за месяц», те же часы, только агрегированные менеджером.
   Решение: утилизация считается ТОЛЬКО по worklog-часам (work_date NOT NULL),
   а ПМ-сводка становится статусом source (pm_summary у людей без worklog'ов).
   from_pm_summary (bool_or) не годился: для «2 ч worklog + 168 ч ПМ» он тоже
   True и прятал проблему; правильный признак детализации - bool_and.

2. Норма 168 константой. Ноябрь по производственному календарю - 160 ч
   (праздник 4-го), декабрь - своя. Норма = sum(work_hours) календаря
   за рабочие дни месяца.

3. Отсутствия не участвовали. Знаменатель: календарная_норма_месяца
   минус рабочие часы дней из absences. Время отсутствия берётся из
   календаря этого дня (не глобальные 8): предпраздничный короткий день
   = 7 ч, обычный рабочий = 8 ч, выходной = 0 ч (болезнь в субботу
   норму не «съедает»). Вилка «дни или часы» закрыта в пользу календаря.

4. Деление на ноль: человек весь месяц в отпуске -> NULL, а не ошибка.

Эталон ТЗ: норма 160, болел 8 ч, списано 76 -> 76/(160-8) = 50.0%
(proверено тестом tests/test_utilization.py).
"""

from alembic import op

revision = "000000000007"
down_revision = "000000000006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CREATE OR REPLACE VIEW не умеет менять имена/порядок колонок
    # (Postgres требует совпадения со старыми), поэтому сначала drop.
    op.execute("DROP VIEW IF EXISTS v_utilization;")
    op.execute("""
        CREATE OR REPLACE VIEW v_utilization AS
        WITH worklog AS (          -- только детальные часы; ПМ-сводки сюда не входят
            SELECT f.employee_id,
                   date_trunc('month', f.work_date)::date AS period,
                   sum(f.hours_spent)                     AS hours
            FROM fact_hours f
            WHERE f.work_date IS NOT NULL
            GROUP BY 1, 2
        ),
        pm AS (                    -- сводные строки: у кого вообще нет worklog'ов
            SELECT f.employee_id,
                   f.period,
                   sum(f.hours_spent) AS hours
            FROM fact_hours f
            WHERE f.work_date IS NULL
            GROUP BY 1, 2
        ),
        norm AS (                  -- норму считает календарь, не константа
            SELECT date_trunc('month', c.calendar_date)::date AS period,
                   sum(c.work_hours) FILTER (WHERE c.is_working_day) AS norm_hours
            FROM production_calendar c
            GROUP BY 1
        ),
        abs_h AS (                 -- отсутствия в часах этого дня календаря
            SELECT a.employee_id,
                   date_trunc('month', a.absence_date)::date AS period,
                   sum(COALESCE(c.work_hours, 0))            AS absent_hours
            FROM absences a
            LEFT JOIN production_calendar c ON c.calendar_date = a.absence_date
            GROUP BY 1, 2
        )
        SELECT e.id                AS employee_id,
               e.full_name,
               m.period,
               m.hours,
               n.norm_hours,
               COALESCE(a.absent_hours, 0)                          AS absent_hours,
               round(n.norm_hours - COALESCE(a.absent_hours, 0), 2) AS available_hours,
               m.source,
               round(m.hours
                     / NULLIF(n.norm_hours - COALESCE(a.absent_hours, 0), 0)
                     * 100, 1)                                      AS utilization_pct
        FROM employees e
        JOIN LATERAL (
            SELECT period, hours, 'worklog'::text AS source FROM worklog w
            WHERE w.employee_id = e.id
            UNION ALL
            SELECT p.period, p.hours, 'pm_summary' FROM pm p
            WHERE p.employee_id = e.id
              AND NOT EXISTS (SELECT 1 FROM worklog w2
                              WHERE w2.employee_id = e.id
                                AND w2.period = p.period)
        ) m ON TRUE
        LEFT JOIN norm n ON n.period = m.period
        LEFT JOIN abs_h a ON a.employee_id = e.id AND a.period = m.period;
    """)


def downgrade() -> None:
    # возвращаем вьюху к состоянию 0006 (сумма всех строк, норма 168)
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
