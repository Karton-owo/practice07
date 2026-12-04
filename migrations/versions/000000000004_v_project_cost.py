"""
Миграция 0004: вьюхи v_fact_cost и v_project_cost.

v_fact_cost — слой деталей: одна строка = один факт часа + его ставка.
  LEFT JOIN LATERAL выбран осознанно: на одну дату у сотрудника в истории
  может оказаться две ставки (например, при ошибке импорта). Обычный JOIN
  размножил бы строку факта, и часы посчитались бы дважды. LATERAL ... LIMIT 1
  фиксирует выбор «ровно одна ставка на дату» и защищает от дублей.

v_project_cost — слой агрегации по проектам. Строится поверх v_fact_cost.
  Разделение на два слоя — это «уровень деталей vs уровень агрегации»:
  по v_fact_cost можно сверять конкретный час конкретного человека,
  v_project_cost — сводный отчёт для бизнеса.

has_rate в v_fact_cost — индикатор дыры в справочнике ставок.
  Если в v_project_cost колонка hours_without_rate > 0, это сигнал
  «надо наполнить справочник», а не «0 рублей, и так сойдёт».
"""

from alembic import op

revision = "000000000004"
down_revision = "000000000003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Слой 1: минутная детализация.
    # charge_date = COALESCE(work_date, period) — единая «дата привязки»
    # для обоих видов строк fact_hours (детальные и сводные по месяцу).
    # LATERAL ... LIMIT 1 страхует от дублей строк факта, если в rates
    # вдруг окажутся две ставки на одну дату (защита от размножения).
    op.execute("""
        CREATE OR REPLACE VIEW v_fact_cost AS
        SELECT
            f.id,
            f.project_id,
            f.employee_id,
            COALESCE(f.work_date, f.period)       AS charge_date,
            f.hours_spent,
            f.hours_spent * r.hourly_rate         AS cost,
            r.hourly_rate,
            (r.id IS NOT NULL)                    AS has_rate
        FROM fact_hours f
        LEFT JOIN LATERAL (
            SELECT r.id, r.hourly_rate
            FROM rates r
            WHERE r.employee_id = f.employee_id
              AND COALESCE(f.work_date, f.period)
                  BETWEEN r.valid_from
                      AND COALESCE(r.valid_to, 'infinity'::date)
            ORDER BY r.valid_from DESC
            LIMIT 1
        ) r ON TRUE;
    """)

    # Слой 2: свод по проектам. Строится поверх v_fact_cost.
    # hours_without_rate — индикатор дыры в справочнике ставок.
    op.execute("""
        CREATE OR REPLACE VIEW v_project_cost AS
        SELECT
            p.id                                                    AS project_id,
            p.name                                                  AS project_name,
            sum(fc.hours_spent)                                     AS own_hours,
            sum(fc.cost)                                            AS total_cost,
            sum(fc.hours_spent) FILTER (WHERE NOT fc.has_rate)      AS hours_without_rate,
            count(*)            FILTER (WHERE NOT fc.has_rate)      AS rows_without_rate
        FROM v_fact_cost fc
        JOIN projects p ON p.id = fc.project_id
        GROUP BY p.id, p.name
        ORDER BY p.name;
    """)


def downgrade() -> None:
    # Сводная вьюха зависит от детальной — дропаем её первой,
    # иначе Postgres откажется удалять v_fact_cost.
    op.execute("DROP VIEW IF EXISTS v_project_cost;")
    op.execute("DROP VIEW IF EXISTS v_fact_cost;")
