"""0008: аллокация общих проектов

Revision ID: 000000000008
Revises: 000000000007
Create Date: 2026-12-07

Что делает миграция
-------------------
1. `v_allocation_status` — диагностика справочника весов: по каждому общему
   проекту показывает количество правил, сумму весов и статус
   `ok | no_rules | bad_sum | not_general`.
2. `v_fact_cost_allocated` — уровень факта: если проект общий и веса корректны
   (`status = 'ok'`), строка факта размножается на целевые проекты
   пропорционально `weight_coefficient`. Если весов нет или сумма не 1 —
   строка остаётся в собственном проекте (fallback), чтобы часы не исчезли.
3. `v_project_cost` — витрина: `own_hours + hours_from_general = total_hours`,
   `own_cost + cost_from_general = total_cost`.

Почему общий проект исключается из `v_project_cost`
----------------------------------------------------
Общий проект — это распределяемый пул, а не место затрат. Если оставить его
строку с `own_hours` и одновременно добавить те же часы целевым проектам,
сумма `total_hours` по проектам станет больше `sum(fact_hours.hours_spent)`
(двойной счёт). Поэтому общий проект со `status='ok'` в витрину не попадает:
его часы живут в `hours_from_general` целевых проектов. Для трассировки
остаётся `v_allocation_status`.

Общий проект без правил (или с `bad_sum`) остаётся в витрине как обычный:
тогда инвариант «сумма total_hours = сумма фактов» выполняется даже на
незаполненном справочнике, а `v_allocation_status` честно показывает дыру.

Стоимость без ставки
--------------------
`allocated_cost` для строки без ставки остаётся NULL (как и `v_fact_cost.cost`),
а `hours_from_general_without_rate` показывает, сколько распределённых часов
пока не имеют ставки. Ноль рублей молча не подставляем.
"""

from alembic import op

revision = "000000000008"
down_revision = "000000000007"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
-- Зависимости: v_project_cost ссылается на v_fact_cost_allocated,
-- а тот — на v_allocation_status. Дропаем в обратном порядке.
DROP VIEW IF EXISTS v_project_cost;
DROP VIEW IF EXISTS v_fact_cost_allocated;
DROP VIEW IF EXISTS v_allocation_status;

-- 1. Статус справочника весов.
--    Показываем и общие проекты без правил, и (для диагностики) чужие правила
--    на не-общих проектах: последние в аллокации не участвуют.
CREATE VIEW v_allocation_status AS
SELECT
    p.id                                   AS project_id,
    p.name                                 AS project_name,
    COALESCE(p.is_general, false)          AS is_general,
    count(r.id)                            AS rule_count,
    COALESCE(sum(r.weight_coefficient), 0) AS weight_sum,
    CASE
        WHEN NOT COALESCE(p.is_general, false) THEN 'not_general'
        WHEN count(r.id) = 0                   THEN 'no_rules'
        WHEN sum(r.weight_coefficient) = 1     THEN 'ok'
        ELSE 'bad_sum'
    END                                    AS status
FROM projects p
LEFT JOIN allocation_rules r ON r.general_project_id = p.id
WHERE COALESCE(p.is_general, false) OR r.id IS NOT NULL
GROUP BY p.id, p.name, p.is_general;

-- 2. Уровень факта: одна строка факта -> одна строка на целевой проект.
--    LEFT JOIN allocation_rules + условие в SELECT: для не-общего проекта
--    (или общего без корректных весов) правило не подходит, и остаётся
--    ровно одна строка с исходным project_id.
CREATE VIEW v_fact_cost_allocated AS
WITH base AS (
    SELECT
        fc.id,
        fc.project_id,
        fc.employee_id,
        fc.charge_date,
        fc.hours_spent,
        fc.cost,
        fc.hourly_rate,
        fc.has_rate,
        p.is_general                       AS source_is_general,
        p.name                             AS source_project_name,
        COALESCE(s.status, 'not_general')  AS allocation_status
    FROM v_fact_cost fc
    JOIN projects p ON p.id = fc.project_id
    LEFT JOIN v_allocation_status s ON s.project_id = p.id
)
SELECT
    b.id                                   AS fact_id,
    b.employee_id,
    b.charge_date,
    b.hours_spent,
    b.hourly_rate,
    b.cost,
    b.has_rate,
    b.project_id                           AS source_project_id,
    b.source_project_name,
    b.source_is_general,
    CASE
        WHEN b.source_is_general AND b.allocation_status = 'ok'
        THEN r.target_project_id
        ELSE b.project_id
    END                                    AS project_id,
    CASE
        WHEN b.source_is_general AND b.allocation_status = 'ok'
        THEN r.target_project_id
        ELSE NULL
    END                                    AS allocated_from_general_id,
    CASE
        WHEN b.source_is_general AND b.allocation_status = 'ok'
        THEN b.hours_spent * r.weight_coefficient
        ELSE b.hours_spent
    END                                    AS allocated_hours,
    CASE
        WHEN b.source_is_general AND b.allocation_status = 'ok'
        THEN b.cost * r.weight_coefficient
        ELSE b.cost
    END                                    AS allocated_cost,
    (b.source_is_general AND b.allocation_status = 'ok') AS is_allocated
FROM base b
LEFT JOIN allocation_rules r
    ON b.source_is_general
   AND b.allocation_status = 'ok'
   AND r.general_project_id = b.project_id;

-- 3. Витрина по проектам.
--    own_* — прямые факты проекта; *_from_general — пришедшее распределение.
--    Общие проекты со status='ok' исключены: их часы уже в целевых.
CREATE VIEW v_project_cost AS
WITH direct AS (
    SELECT
        project_id,
        sum(hours_spent)                                      AS own_hours,
        sum(cost)                                             AS own_cost,
        sum(hours_spent) FILTER (WHERE NOT has_rate)           AS own_hours_without_rate,
        count(*)         FILTER (WHERE NOT has_rate)           AS own_rows_without_rate
    FROM v_fact_cost
    GROUP BY project_id
),
incoming AS (
    SELECT
        project_id,
        sum(allocated_hours)                                  AS hours_from_general,
        sum(allocated_cost)                                   AS cost_from_general,
        sum(allocated_hours) FILTER (WHERE NOT has_rate)      AS hours_from_general_without_rate
    FROM v_fact_cost_allocated
    WHERE is_allocated
    GROUP BY project_id
)
SELECT
    p.id                                                      AS project_id,
    p.name                                                    AS project_name,
    COALESCE(p.is_general, false)                             AS is_general,
    COALESCE(d.own_hours, 0)                                  AS own_hours,
    COALESCE(i.hours_from_general, 0)                         AS hours_from_general,
    COALESCE(d.own_hours, 0) + COALESCE(i.hours_from_general, 0) AS total_hours,
    COALESCE(d.own_cost, 0)                                   AS own_cost,
    COALESCE(i.cost_from_general, 0)                          AS cost_from_general,
    COALESCE(d.own_cost, 0) + COALESCE(i.cost_from_general, 0) AS total_cost,
    COALESCE(d.own_hours_without_rate, 0)
        + COALESCE(i.hours_from_general_without_rate, 0)      AS hours_without_rate,
    COALESCE(d.own_rows_without_rate, 0)                      AS rows_without_rate,
    COALESCE(i.hours_from_general_without_rate, 0)            AS hours_from_general_without_rate
FROM projects p
LEFT JOIN direct d ON d.project_id = p.id
LEFT JOIN incoming i ON i.project_id = p.id
LEFT JOIN v_allocation_status s ON s.project_id = p.id
WHERE (COALESCE(d.own_hours, 0) > 0 OR COALESCE(i.hours_from_general, 0) > 0)
  AND NOT (COALESCE(p.is_general, false) AND s.status = 'ok');
"""


DOWNGRADE_SQL = """
DROP VIEW IF EXISTS v_project_cost;
DROP VIEW IF EXISTS v_fact_cost_allocated;
DROP VIEW IF EXISTS v_allocation_status;

-- Возврат к состоянию 0004: без аллокации.
CREATE VIEW v_project_cost AS
SELECT
    p.id                                                    AS project_id,
    p.name                                                  AS project_name,
    sum(fc.hours_spent)                                     AS own_hours,
    sum(fc.cost)                                            AS total_cost,
    sum(fc.hours_spent) FILTER (WHERE NOT fc.has_rate)      AS hours_without_rate,
    count(*)            FILTER (WHERE NOT fc.has_rate)      AS rows_without_rate
FROM v_fact_cost fc
JOIN projects p ON p.id = fc.project_id
GROUP BY p.id, p.name;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
