"""0011: витрина стоимости проектов с группировкой «общий → целевые».

Зачем отдельная вьюха, если есть v_project_cost:
- v_project_cost — плоский список. По правилам аллокации общий проект со
  статусом 'ok' из него исключён (его часы уже в целевых), поэтому в отчёте
  не видно, откуда пришла доля.
- v_project_cost_tree добавляет строку-заголовок общего проекта и строки его
  целевых проектов (включая цели с нулём часов), чтобы в одной таблице было
  видно дерево аллокации и вес каждого направления.

Сложность (группировка, суммы по группе, порядок) остаётся в SQL; Python/UI
только раскладывает готовые строки по секциям.

Колонки
-------
row_type        : 'general' | 'target' | 'plain'
weight_coefficient: вес цели в группе (для target), NULL для остальных
pair_hours / pair_cost: сколько часов/денег пришло цели именно из ЭТОГО
                общего проекта (для target), а не из всех источников.
group_hours / group_cost: сумма распределения по всей группе (для general).
sort_group      : id общего проекта, по которому сортируются строки.
"""

from alembic import op

revision = "000000000011"
down_revision = "000000000010"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
DROP VIEW IF EXISTS v_project_cost_tree;

CREATE VIEW v_project_cost_tree AS
WITH
-- Общие проекты, у которых набор весов корректен (сумма = 1).
valid_general AS (
    SELECT project_id, project_name, rule_count
    FROM v_allocation_status
    WHERE is_general AND status = 'ok'
),
-- Все цели валидных общих проектов, включая те, у которых ещё нет фактов.
targets AS (
    SELECT
        r.general_project_id,
        r.target_project_id,
        r.weight_coefficient,
        tp.name                                  AS target_project_name,
        COALESCE(tp.is_general, false)           AS target_is_general
    FROM allocation_rules r
    JOIN valid_general g ON g.project_id = r.general_project_id
    JOIN projects tp ON tp.id = r.target_project_id
),
-- Сколько часов/денег реально распределено по каждой паре общий -> цель.
alloc AS (
    SELECT
        -- source_project_id — это исходный общий проект. Поле
        -- allocated_from_general_id в 0008 хранит id цели, поэтому здесь
        -- опираемся на source_project_id (см. тест на дерево).
        a.source_project_id                      AS general_project_id,
        a.project_id                             AS target_project_id,
        sum(a.allocated_hours)                   AS allocated_hours,
        sum(a.allocated_cost)                    AS allocated_cost,
        sum(a.allocated_hours) FILTER (WHERE NOT a.has_rate)
                                                 AS hours_without_rate
    FROM v_fact_cost_allocated a
    WHERE a.is_allocated
    GROUP BY a.source_project_id, a.project_id
),
group_stats AS (
    SELECT
        t.general_project_id,
        count(*)::bigint                         AS target_count,
        COALESCE(sum(a.allocated_hours), 0)      AS group_hours,
        COALESCE(sum(a.allocated_cost), 0)       AS group_cost,
        COALESCE(sum(a.hours_without_rate), 0)   AS group_hours_without_rate
    FROM targets t
    LEFT JOIN alloc a
      ON a.general_project_id = t.general_project_id
     AND a.target_project_id = t.target_project_id
    GROUP BY t.general_project_id
),
-- Строка-заголовок группы. «Собственные часы» общего проекта — это его
-- исходные факты, которые целиком распределяются по целям (сумма весов = 1).
general_rows AS (
    SELECT
        'general'::text                          AS row_type,
        g.project_id,
        g.project_name,
        true                                     AS is_general,
        g.project_id                             AS general_project_id,
        g.project_name                           AS general_project_name,
        NULL::numeric                            AS weight_coefficient,
        COALESCE(gs.group_hours, 0)              AS own_hours,
        0::numeric                               AS hours_from_general,
        COALESCE(gs.group_hours, 0)              AS total_hours,
        COALESCE(gs.group_cost, 0)               AS own_cost,
        0::numeric                               AS cost_from_general,
        COALESCE(gs.group_cost, 0)               AS total_cost,
        COALESCE(gs.group_hours_without_rate, 0) AS hours_without_rate,
        'ok'::text                               AS allocation_status,
        g.rule_count,
        COALESCE(gs.target_count, 0)             AS target_count,
        COALESCE(gs.group_hours, 0)              AS group_hours,
        COALESCE(gs.group_cost, 0)               AS group_cost,
        COALESCE(gs.group_hours_without_rate, 0) AS group_hours_without_rate,
        g.project_id                             AS sort_group,
        g.project_name                           AS sort_group_name,
        0::numeric                               AS pair_hours,
        0::numeric                               AS pair_cost,
        0::numeric                               AS pair_hours_without_rate
    FROM valid_general g
    LEFT JOIN group_stats gs ON gs.general_project_id = g.project_id
),
-- Строка целевого проекта: собственные факты + распределённая доля.
target_rows AS (
    SELECT
        'target'::text                           AS row_type,
        t.target_project_id                      AS project_id,
        t.target_project_name                    AS project_name,
        t.target_is_general                      AS is_general,
        t.general_project_id,
        g.project_name                           AS general_project_name,
        t.weight_coefficient,
        COALESCE(c.own_hours, 0)                 AS own_hours,
        COALESCE(c.hours_from_general, 0)        AS hours_from_general,
        COALESCE(c.total_hours, 0)               AS total_hours,
        COALESCE(c.own_cost, 0)                  AS own_cost,
        COALESCE(c.cost_from_general, 0)         AS cost_from_general,
        COALESCE(c.total_cost, 0)                AS total_cost,
        COALESCE(c.hours_without_rate, 0)        AS hours_without_rate,
        'ok'::text                               AS allocation_status,
        g.rule_count,
        gs.target_count,
        gs.group_hours,
        gs.group_cost,
        gs.group_hours_without_rate,
        t.general_project_id                     AS sort_group,
        g.project_name                           AS sort_group_name,
        COALESCE(a.allocated_hours, 0)           AS pair_hours,
        COALESCE(a.allocated_cost, 0)            AS pair_cost,
        COALESCE(a.hours_without_rate, 0)        AS pair_hours_without_rate
    FROM targets t
    JOIN valid_general g ON g.project_id = t.general_project_id
    JOIN group_stats gs ON gs.general_project_id = t.general_project_id
    LEFT JOIN v_project_cost c ON c.project_id = t.target_project_id
    LEFT JOIN alloc a
      ON a.general_project_id = t.general_project_id
     AND a.target_project_id = t.target_project_id
),
-- Обычные проекты: не цели валидной группы и не валидные общие проекты.
-- Сюда же попадают общие проекты без правил / с неверной суммой весов:
-- UI подсветит их и предложит настроить аллокацию.
plain_rows AS (
    SELECT
        'plain'::text                            AS row_type,
        c.project_id,
        c.project_name,
        COALESCE(p.is_general, false)            AS is_general,
        NULL::integer                            AS general_project_id,
        NULL::text                               AS general_project_name,
        NULL::numeric                            AS weight_coefficient,
        c.own_hours,
        c.hours_from_general,
        c.total_hours,
        c.own_cost,
        c.cost_from_general,
        c.total_cost,
        c.hours_without_rate,
        COALESCE(s.status, 'not_general')::text  AS allocation_status,
        COALESCE(s.rule_count, 0)::bigint        AS rule_count,
        0::bigint                                AS target_count,
        c.total_hours                            AS group_hours,
        c.total_cost                             AS group_cost,
        c.hours_without_rate                     AS group_hours_without_rate,
        NULL::integer                            AS sort_group,
        NULL::text                               AS sort_group_name,
        0::numeric                               AS pair_hours,
        0::numeric                               AS pair_cost,
        0::numeric                               AS pair_hours_without_rate
    FROM v_project_cost c
    JOIN projects p ON p.id = c.project_id
    LEFT JOIN v_allocation_status s ON s.project_id = c.project_id
    WHERE NOT EXISTS (
        SELECT 1 FROM targets t WHERE t.target_project_id = c.project_id
    )
      AND NOT (COALESCE(p.is_general, false) AND COALESCE(s.status, '') = 'ok')
)
SELECT * FROM general_rows
UNION ALL
SELECT * FROM target_rows
UNION ALL
SELECT * FROM plain_rows;
"""


DOWNGRADE_SQL = """
DROP VIEW IF EXISTS v_project_cost_tree;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
