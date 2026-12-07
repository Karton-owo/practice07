"""0010: три функции поиска (индивидуальное задание)

Revision ID: 000000000010
Revises: 000000000009
Create Date: 2026-12-07

Требование: хранимые процедуры поиска по ряду критериев, не менее 3 критериев
на функцию. Все функции — `LANGUAGE sql STABLE`, без динамического SQL:
параметры подставляются как значения, а не склеиваются в строку.

Общее правило: NULL или пустая строка = критерий не задан. Это позволяет
вызывать функцию с любым набором фильтров, не плодя перегрузки.

1. fn_find_projects(name, class, is_general, min_hours)
   Ищет проекты по имени (ILIKE), классу (ILIKE), признаку общего проекта и
   минимальным ПРЯМЫМ часам. Специально не использует v_project_cost: общие
   проекты со status='ok' из витрины исключены, но искать их по is_general
   всё равно нужно.
2. fn_find_worklogs(login, date_from, date_to, project)
   Worklog'и сотрудника за период по проекту (только work_date IS NOT NULL;
   ПМ-сводки — не worklog). Ставка и стоимость — из v_fact_cost.
3. fn_utilization_search(month, min_pct, role)
   Сотрудники с утилизацией не ниже порога, фильтр по роли. LEFT JOIN от
   employees: при p_min_pct = 0 видны и люди без строк утилизации (0%).
"""

from alembic import op

revision = "000000000010"
down_revision = "000000000009"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
-- ---------------------------------------------------------------------------
-- 1. Поиск проектов: имя, класс, общий/не общий, минимальные часы.
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS fn_find_projects(text, text, boolean, numeric);

CREATE FUNCTION fn_find_projects(
    p_name       text    DEFAULT NULL,
    p_class      text    DEFAULT NULL,
    p_is_general boolean DEFAULT NULL,
    p_min_hours  numeric DEFAULT NULL
)
RETURNS TABLE (
    project_id   integer,
    project_name text,
    class_name   text,
    is_general   boolean,
    total_hours  numeric,
    total_cost   numeric
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        p.id,
        p.name::text,
        pc.name::text,
        COALESCE(p.is_general, false),
        COALESCE(h.hours, 0),
        COALESCE(c.cost, 0)
    FROM projects p
    LEFT JOIN project_class pc ON pc.id = p.class_id
    LEFT JOIN LATERAL (
        SELECT sum(f.hours_spent) AS hours
        FROM fact_hours f
        WHERE f.project_id = p.id
    ) h ON TRUE
    LEFT JOIN LATERAL (
        SELECT sum(fc.cost) AS cost
        FROM v_fact_cost fc
        WHERE fc.project_id = p.id
    ) c ON TRUE
    WHERE (p_name IS NULL OR p_name = '' OR p.name ILIKE '%' || p_name || '%')
      AND (p_class IS NULL OR p_class = '' OR pc.name ILIKE '%' || p_class || '%')
      AND (p_is_general IS NULL OR COALESCE(p.is_general, false) = p_is_general)
      AND (p_min_hours IS NULL OR COALESCE(h.hours, 0) >= p_min_hours)
    ORDER BY p.name;
$$;

-- ---------------------------------------------------------------------------
-- 2. Поиск worklog'ов: сотрудник, период, проект.
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS fn_find_worklogs(text, date, date, text);

CREATE FUNCTION fn_find_worklogs(
    p_login     text DEFAULT NULL,
    p_date_from date DEFAULT NULL,
    p_date_to   date DEFAULT NULL,
    p_project   text DEFAULT NULL
)
RETURNS TABLE (
    worklog_id   integer,
    jira_login   text,
    full_name    text,
    work_date    date,
    project_name text,
    issue_key    text,
    hours_spent  numeric,
    hourly_rate  numeric,
    cost         numeric
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        f.id,
        e.jira_login::text,
        e.full_name::text,
        f.work_date,
        p.name::text,
        f.jira_issue_key::text,
        f.hours_spent,
        fc.hourly_rate,
        fc.cost
    FROM fact_hours f
    JOIN employees e ON e.id = f.employee_id
    JOIN projects p ON p.id = f.project_id
    LEFT JOIN v_fact_cost fc ON fc.id = f.id
    WHERE f.work_date IS NOT NULL
      AND (p_login IS NULL OR p_login = ''
           OR e.jira_login ILIKE '%' || p_login || '%'
           OR e.full_name ILIKE '%' || p_login || '%')
      AND (p_date_from IS NULL OR f.work_date >= p_date_from)
      AND (p_date_to IS NULL OR f.work_date <= p_date_to)
      AND (p_project IS NULL OR p_project = '' OR p.name ILIKE '%' || p_project || '%')
    ORDER BY f.work_date DESC, f.id DESC;
$$;

-- ---------------------------------------------------------------------------
-- 3. Поиск утилизации: месяц, минимальный процент, роль.
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS fn_utilization_search(date, numeric, text);

CREATE FUNCTION fn_utilization_search(
    p_month   date DEFAULT NULL,
    p_min_pct numeric DEFAULT NULL,
    p_role    text DEFAULT NULL
)
RETURNS TABLE (
    employee_id     integer,
    full_name       text,
    role            text,
    period          date,
    hours           numeric,
    norm_hours      numeric,
    absent_hours    numeric,
    available_hours numeric,
    utilization_pct numeric,
    source          text
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        e.id,
        e.full_name::text,
        e.role::text,
        u.period,
        u.hours,
        u.norm_hours,
        u.absent_hours,
        u.available_hours,
        u.utilization_pct,
        u.source
    FROM employees e
    LEFT JOIN v_utilization u
      ON u.employee_id = e.id
     AND (p_month IS NULL OR u.period = date_trunc('month', p_month)::date)
    WHERE (p_month IS NULL OR u.period IS NOT NULL)
      AND (p_min_pct IS NULL OR COALESCE(u.utilization_pct, 0) >= p_min_pct)
      AND (p_role IS NULL OR p_role = '' OR e.role ILIKE '%' || p_role || '%')
    ORDER BY u.utilization_pct DESC NULLS LAST, e.full_name;
$$;
"""


DOWNGRADE_SQL = """
DROP FUNCTION IF EXISTS fn_utilization_search(date, numeric, text);
DROP FUNCTION IF EXISTS fn_find_worklogs(text, date, date, text);
DROP FUNCTION IF EXISTS fn_find_projects(text, text, boolean, numeric);
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
