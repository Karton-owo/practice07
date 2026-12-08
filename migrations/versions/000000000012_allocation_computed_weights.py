"""0012: веса аллокации считаются из собственных часов целей.

Почему меняем расчёт
--------------------
До 0011 вес задавался вручную в `allocation_rules.weight_coefficient` и
использовался как множитель часов/стоимости общего проекта. На практике у
целевых проектов уже есть собственные списанные часы, поэтому правильнее
брать их за основу: вес цели — это её доля в сумме собственных часов всех
целей группы.

    weight(цель) = own_hours(цель) / SUM(own_hours всех целей группы)

Если у всех целей группы ещё нет часов (например, правила только настроили),
делим поровну, чтобы часы общего проекта не потерялись. Ровно одна цель
получает остаток округления — так сумма весов всегда ровно 1 и инвариант
«сумма total_hours = сумма фактов» сохраняется.

Что меняется в БД
-----------------
1. `v_allocation_weights` — единственный источник веса. Считается из
   `v_fact_cost` (прямые факты цели), поэтому не зависит от других общих
   проектов и не даёт рекурсии.
2. `v_allocation_status` — статус теперь `ok`, если у общего проекта есть
   цели; ручная сумма весов больше не решает, будет ли аллокация.
3. `v_fact_cost_allocated` — размножает факт общего проекта по вычисленным
   весам, а не по сохранённому `weight_coefficient`.
4. `v_project_cost`, `v_allocation_details`, `v_project_cost_report` —
   пересозданы поверх новой формулы.

Зачем оставляем `allocation_rules.weight_coefficient`
-----------------------------------------------------
Это снимок вычисленного веса на момент сохранения набора целей. Он нужен:
- constraint-триггеру `trg_allocation_weights_sum` (индивидуальное задание
  колледжа требует проверку суммы весов в БД);
- API/UI для обратной совместимости чтения набора.
Отчёт и распределение его больше не используют — источник истины это
`v_allocation_weights`.

CHECK ослаблен до `>= 0`: цель без собственных часов получает вес 0 и не
должна блокировать настройку. Точность расширена до 6 знаков, чтобы снимок
весов был ближе к расчётному.
"""

from alembic import op

revision = "000000000012"
down_revision = "000000000011"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
-- ---------------------------------------------------------------------------
-- 1. Зависимости: дропаем в порядке от витрин к базовым вьюхам.
--    ALTER COLUMN TYPE нельзя выполнять, пока у него зависят view'ы,
--    поэтому сначала дропаем зависимости, потом меняем тип.
-- ---------------------------------------------------------------------------
DROP VIEW IF EXISTS v_project_cost_report;
DROP VIEW IF EXISTS v_allocation_details;
DROP VIEW IF EXISTS v_project_cost;
DROP VIEW IF EXISTS v_fact_cost_allocated;
DROP VIEW IF EXISTS v_allocation_status;
DROP VIEW IF EXISTS v_allocation_weights;

-- ---------------------------------------------------------------------------
-- 0. Снимок веса: разрешаем 0 для целей без собственных часов.
-- ---------------------------------------------------------------------------
ALTER TABLE allocation_rules
    DROP CONSTRAINT IF EXISTS allocation_rules_weight_coefficient_check;

ALTER TABLE allocation_rules
    ALTER COLUMN weight_coefficient TYPE NUMERIC(9, 6);

ALTER TABLE allocation_rules
    ADD CONSTRAINT allocation_rules_weight_coefficient_check
    CHECK (weight_coefficient >= 0 AND weight_coefficient <= 1);

-- ---------------------------------------------------------------------------
-- 2. Вычисленные веса: доля собственных часов цели в группе.
--    Сортировка по часам возрастанию нужна, чтобы остаток округления
--    достался самой крупной цели, а цели с нулём часов остались с весом 0.
-- ---------------------------------------------------------------------------
CREATE VIEW v_allocation_weights AS
WITH targets AS (
    SELECT r.general_project_id, r.target_project_id
    FROM allocation_rules r
    JOIN projects gp ON gp.id = r.general_project_id
    WHERE COALESCE(gp.is_general, false)
),
own AS (
    SELECT project_id, sum(hours_spent)::numeric AS own_hours
    FROM v_fact_cost
    GROUP BY project_id
),
grouped AS (
    SELECT
        t.general_project_id,
        t.target_project_id,
        COALESCE(o.own_hours, 0)::numeric AS target_own_hours,
        count(*) OVER (
            PARTITION BY t.general_project_id
        )::numeric AS target_count,
        COALESCE(
            sum(COALESCE(o.own_hours, 0)) OVER (
                PARTITION BY t.general_project_id
            ),
            0
        )::numeric AS group_own_hours
    FROM targets t
    LEFT JOIN own o ON o.project_id = t.target_project_id
),
raw AS (
    SELECT
        *,
        CASE
            WHEN group_own_hours > 0
            THEN target_own_hours / group_own_hours
            ELSE 1::numeric / target_count
        END AS raw_weight
    FROM grouped
),
ordered AS (
    SELECT
        *,
        row_number() OVER (
            PARTITION BY general_project_id
            ORDER BY target_own_hours, target_project_id
        ) AS rn,
        sum(raw_weight) OVER (
            PARTITION BY general_project_id
            ORDER BY target_own_hours, target_project_id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS prev_weight
    FROM raw
)
SELECT
    general_project_id,
    target_project_id,
    target_own_hours,
    group_own_hours,
    target_count,
    CASE
        WHEN rn = target_count
        THEN 1::numeric - COALESCE(prev_weight, 0)
        ELSE raw_weight
    END AS weight_coefficient
FROM ordered;

-- ---------------------------------------------------------------------------
-- 3. Статус: аллокация включена, если у общего проекта есть цели.
--    weight_sum — сумма уже вычисленных весов (для диагностики).
-- ---------------------------------------------------------------------------
CREATE VIEW v_allocation_status AS
WITH rule_stats AS (
    SELECT general_project_id AS project_id, count(*)::bigint AS rule_count
    FROM allocation_rules
    GROUP BY general_project_id
),
weight_stats AS (
    SELECT
        general_project_id AS project_id,
        sum(weight_coefficient) AS weight_sum
    FROM v_allocation_weights
    GROUP BY general_project_id
)
SELECT
    p.id                            AS project_id,
    p.name                          AS project_name,
    COALESCE(p.is_general, false)   AS is_general,
    COALESCE(rs.rule_count, 0)      AS rule_count,
    COALESCE(ws.weight_sum, 0)      AS weight_sum,
    CASE
        WHEN NOT COALESCE(p.is_general, false) THEN 'not_general'
        WHEN COALESCE(rs.rule_count, 0) = 0    THEN 'no_rules'
        ELSE 'ok'
    END                             AS status
FROM projects p
LEFT JOIN rule_stats rs ON rs.project_id = p.id
LEFT JOIN weight_stats ws ON ws.project_id = p.id
WHERE COALESCE(p.is_general, false) OR COALESCE(rs.rule_count, 0) > 0;

-- ---------------------------------------------------------------------------
-- 4. Уровень факта: общий проект размножается по вычисленным весам.
-- ---------------------------------------------------------------------------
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
    COALESCE(w.target_project_id, b.project_id) AS project_id,
    w.target_project_id                    AS allocated_from_general_id,
    CASE
        WHEN w.target_project_id IS NOT NULL
        THEN b.hours_spent * w.weight_coefficient
        ELSE b.hours_spent
    END                                    AS allocated_hours,
    CASE
        WHEN w.target_project_id IS NOT NULL
        THEN b.cost * w.weight_coefficient
        ELSE b.cost
    END                                    AS allocated_cost,
    (w.target_project_id IS NOT NULL)      AS is_allocated
FROM base b
LEFT JOIN v_allocation_weights w
    ON b.source_is_general
   AND b.allocation_status = 'ok'
   AND w.general_project_id = b.project_id;

-- ---------------------------------------------------------------------------
-- 5. Витрина по проектам. Структура колонок как в 0008/0011.
-- ---------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------
-- 6. Детали для боковой панели. Новые колонки target_own_hours и
--    group_own_hours показывают базу расчёта веса.
-- ---------------------------------------------------------------------------
CREATE VIEW v_allocation_details AS
WITH valid_general AS (
    SELECT project_id, project_name, rule_count
    FROM v_allocation_status
    WHERE is_general AND status = 'ok'
),
pairs AS (
    SELECT
        w.general_project_id,
        w.target_project_id,
        w.weight_coefficient,
        w.target_own_hours,
        w.group_own_hours,
        w.target_count,
        tp.name                        AS target_project_name,
        COALESCE(tp.is_general, false) AS target_is_general
    FROM v_allocation_weights w
    JOIN valid_general g ON g.project_id = w.general_project_id
    JOIN projects tp ON tp.id = w.target_project_id
),
alloc AS (
    SELECT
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
        max(p.target_count)::bigint             AS target_count,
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
    p.target_own_hours,
    p.group_own_hours,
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

-- ---------------------------------------------------------------------------
-- 7. Плоская витрина отчёта: обычные проекты + строка пула общего проекта.
-- ---------------------------------------------------------------------------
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
DROP VIEW IF EXISTS v_project_cost;
DROP VIEW IF EXISTS v_fact_cost_allocated;
DROP VIEW IF EXISTS v_allocation_status;
DROP VIEW IF EXISTS v_allocation_weights;

ALTER TABLE allocation_rules
    DROP CONSTRAINT IF EXISTS allocation_rules_weight_coefficient_check;

ALTER TABLE allocation_rules
    ALTER COLUMN weight_coefficient TYPE NUMERIC(5, 4);

ALTER TABLE allocation_rules
    ADD CONSTRAINT allocation_rules_weight_coefficient_check
    CHECK (weight_coefficient > 0 AND weight_coefficient <= 1);

-- Возврат к расчёту 0008/0011: вес берётся из allocation_rules.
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


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
