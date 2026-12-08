"""0011: детали аллокации и плоская витрина для отчёта стоимости.

Зачем:
- `v_allocation_details` — одна строка на пару «общий проект -> цель»:
  вес, распределённые часы/деньги, итоги группы и итоги цели. Нужна для
  боковой панели (drawer) в отчёте: и со стороны общего проекта, и со стороны
  целевого видно все связи без отдельных запросов из UI.
- `v_project_cost_report` — плоская витрина для самой таблицы. В отличие от
  `v_project_cost`, она включает строку общего проекта-пула (его собственные
  факты), чтобы в таблице было за что зацепиться бейджем «N проектов».
  Основная таблица остаётся плоской и сортируется по часам/стоимости.

Почему не меняем `v_project_cost`: на него опираются тесты K1 и инвариант
«сумма total_hours = сумма фактов». Витрина отчёта — отдельный слой
представления, а не изменение расчётной вьюхи.
"""

from alembic import op

revision = "000000000011"
down_revision = "000000000010"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
DROP VIEW IF EXISTS v_project_cost_report;
DROP VIEW IF EXISTS v_allocation_details;

-- 1. Детали по каждой паре «общий -> цель».
CREATE VIEW v_allocation_details AS
WITH valid_general AS (
    SELECT project_id, project_name, rule_count
    FROM v_allocation_status
    WHERE is_general AND status = 'ok'
),
pairs AS (
    SELECT
        r.general_project_id,
        r.target_project_id,
        r.weight_coefficient,
        tp.name                        AS target_project_name,
        COALESCE(tp.is_general, false) AS target_is_general
    FROM allocation_rules r
    JOIN valid_general g ON g.project_id = r.general_project_id
    JOIN projects tp ON tp.id = r.target_project_id
),
alloc AS (
    SELECT
        -- source_project_id — исходный общий проект. Поле
        -- allocated_from_general_id в 0008 хранит id цели, поэтому
        -- опираемся на source_project_id.
        a.source_project_id            AS general_project_id,
        a.project_id                   AS target_project_id,
        sum(a.allocated_hours)         AS pair_hours,
        sum(a.allocated_cost)          AS pair_cost,
        sum(a.allocated_hours) FILTER (WHERE NOT a.has_rate)
                                       AS pair_hours_without_rate
    FROM v_fact_cost_allocated a
    WHERE a.is_allocated
    GROUP BY a.source_project_id, a.project_id
),
group_stats AS (
    SELECT
        p.general_project_id,
        count(*)::bigint                        AS target_count,
        COALESCE(sum(a.pair_hours), 0)          AS group_hours,
        COALESCE(sum(a.pair_cost), 0)           AS group_cost,
        COALESCE(sum(a.pair_hours_without_rate), 0)
                                                AS group_hours_without_rate
    FROM pairs p
    LEFT JOIN alloc a
      ON a.general_project_id = p.general_project_id
     AND a.target_project_id = p.target_project_id
    GROUP BY p.general_project_id
)
SELECT
    p.general_project_id,
    g.project_name                              AS general_project_name,
    p.target_project_id,
    p.target_project_name,
    p.target_is_general,
    p.weight_coefficient,
    COALESCE(a.pair_hours, 0)                   AS pair_hours,
    COALESCE(a.pair_cost, 0)                    AS pair_cost,
    COALESCE(a.pair_hours_without_rate, 0)      AS pair_hours_without_rate,
    gs.target_count,
    gs.group_hours,
    gs.group_cost,
    gs.group_hours_without_rate,
    COALESCE(c.own_hours, 0)                    AS target_own_hours,
    COALESCE(c.own_cost, 0)                     AS target_own_cost,
    COALESCE(c.hours_from_general, 0)           AS target_hours_from_general,
    COALESCE(c.total_hours, 0)                  AS target_total_hours,
    COALESCE(c.total_cost, 0)                   AS target_total_cost,
    COALESCE(c.hours_without_rate, 0)           AS target_hours_without_rate
FROM pairs p
JOIN valid_general g ON g.project_id = p.general_project_id
JOIN group_stats gs ON gs.general_project_id = p.general_project_id
LEFT JOIN alloc a
  ON a.general_project_id = p.general_project_id
 AND a.target_project_id = p.target_project_id
LEFT JOIN v_project_cost c ON c.project_id = p.target_project_id;

-- 2. Плоская витрина отчёта: все обычные проекты + строка пула.
CREATE VIEW v_project_cost_report AS
WITH general_summary AS (
    SELECT
        general_project_id          AS project_id,
        general_project_name        AS project_name,
        max(target_count)::bigint   AS target_count,
        max(group_hours)            AS group_hours,
        max(group_cost)             AS group_cost,
        max(group_hours_without_rate) AS group_hours_without_rate
    FROM v_allocation_details
    GROUP BY general_project_id, general_project_name
)
SELECT
    c.project_id,
    c.project_name,
    c.is_general,
    c.own_hours,
    c.hours_from_general,
    c.total_hours,
    c.own_cost,
    c.cost_from_general,
    c.total_cost,
    c.hours_without_rate,
    c.rows_without_rate,
    c.hours_from_general_without_rate,
    COALESCE(gs.target_count, 0)::bigint        AS target_count,
    (gs.project_id IS NOT NULL)                 AS is_pool,
    COALESCE(s.status, 'not_general')::text     AS allocation_status
FROM v_project_cost c
LEFT JOIN general_summary gs ON gs.project_id = c.project_id
LEFT JOIN v_allocation_status s ON s.project_id = c.project_id
UNION ALL
SELECT
    gs.project_id,
    gs.project_name,
    true,
    gs.group_hours,
    0::numeric,
    gs.group_hours,
    gs.group_cost,
    0::numeric,
    gs.group_cost,
    gs.group_hours_without_rate,
    0::bigint,
    0::numeric,
    gs.target_count,
    true,
    'ok'::text
FROM general_summary gs
WHERE NOT EXISTS (
    SELECT 1 FROM v_project_cost c WHERE c.project_id = gs.project_id
);
"""


DOWNGRADE_SQL = """
DROP VIEW IF EXISTS v_project_cost_report;
DROP VIEW IF EXISTS v_allocation_details;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
