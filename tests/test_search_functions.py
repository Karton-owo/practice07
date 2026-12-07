"""K3: три функции поиска по критериям.

Каждая функция принимает не менее трёх критериев; NULL/'' = критерий не задан.
"""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from app.database import SessionLocal


def test_search_functions_by_several_criteria():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        project_id = None
        class_id = None
        try:
            emp_id = db.execute(
                text(
                    """
                    INSERT INTO employees (jira_login, full_name, email, role)
                    VALUES (:login, :name, :email, :role) RETURNING id
                    """
                ),
                {
                    "login": f"test_search_{suffix}",
                    "name": "Тест Поиск",
                    "email": f"test_search_{suffix}@example.com",
                    "role": f"role_{suffix}",
                },
            ).scalar_one()

            class_id = db.execute(
                text(
                    "INSERT INTO project_class (name) VALUES (:n) RETURNING id"
                ),
                {"n": f"TestSearchClass_{suffix}"},
            ).scalar_one()

            project_id = db.execute(
                text(
                    """
                    INSERT INTO projects (name, class_id, is_general)
                    VALUES (:name, :cls, false) RETURNING id
                    """
                ),
                {"name": f"TestSearchProj_{suffix}", "cls": class_id},
            ).scalar_one()

            db.execute(
                text(
                    """
                    INSERT INTO rates
                        (employee_id, monthly_salary, norm_hours, valid_from, valid_to)
                    VALUES (:emp, 100, 1, DATE '2026-11-01', DATE '2026-11-30')
                    """
                ),
                {"emp": emp_id},
            )
            db.execute(
                text(
                    """
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:pid, :emp, DATE '2026-11-10', 6.00, :wl)
                    """
                ),
                {"pid": project_id, "emp": emp_id, "wl": f"wl_search_{suffix}"},
            )
            db.commit()

            # 1. fn_find_projects: имя + класс + not general + минимальные часы.
            projects = db.execute(
                text(
                    """
                    SELECT *
                    FROM fn_find_projects(
                        CAST(:name AS text),
                        CAST(:cls AS text),
                        CAST(:general AS boolean),
                        CAST(:min_hours AS numeric)
                    )
                    """
                ),
                {
                    "name": f"TestSearchProj_{suffix}",
                    "cls": f"TestSearchClass_{suffix}",
                    "general": False,
                    "min_hours": Decimal("5"),
                },
            ).all()
            assert len(projects) == 1
            assert projects[0].project_id == project_id
            assert projects[0].class_name == f"TestSearchClass_{suffix}"
            assert projects[0].is_general is False
            assert projects[0].total_hours == Decimal("6.00")
            assert projects[0].total_cost == Decimal("600.00")

            # Порог по часам выше факта — пусто.
            assert db.execute(
                text(
                    """
                    SELECT count(*) FROM fn_find_projects(
                        CAST(:name AS text), NULL::text, NULL::boolean,
                        CAST(:min_hours AS numeric)
                    )
                    """
                ),
                {"name": f"TestSearchProj_{suffix}", "min_hours": Decimal("10")},
            ).scalar_one() == 0

            # 2. fn_find_worklogs: сотрудник + период + проект.
            worklogs = db.execute(
                text(
                    """
                    SELECT *
                    FROM fn_find_worklogs(
                        CAST(:login AS text),
                        CAST(:d1 AS date),
                        CAST(:d2 AS date),
                        CAST(:proj AS text)
                    )
                    """
                ),
                {
                    "login": f"test_search_{suffix}",
                    "d1": date(2026, 11, 1),
                    "d2": date(2026, 11, 30),
                    "proj": f"TestSearchProj_{suffix}",
                },
            ).all()
            assert len(worklogs) == 1
            assert worklogs[0].worklog_id is not None
            assert worklogs[0].work_date == date(2026, 11, 10)
            assert worklogs[0].hours_spent == Decimal("6.00")
            assert worklogs[0].hourly_rate == Decimal("100.0000")
            assert worklogs[0].cost == Decimal("600.00")

            # Период вне факта — пусто.
            assert db.execute(
                text(
                    """
                    SELECT count(*) FROM fn_find_worklogs(
                        CAST(:login AS text), CAST(:d1 AS date),
                        CAST(:d2 AS date), NULL::text
                    )
                    """
                ),
                {
                    "login": f"test_search_{suffix}",
                    "d1": date(2026, 11, 11),
                    "d2": date(2026, 11, 30),
                },
            ).scalar_one() == 0

            # 3. fn_utilization_search: месяц + порог + роль.
            util = db.execute(
                text(
                    """
                    SELECT *
                    FROM fn_utilization_search(
                        CAST(:m AS date), CAST(:pct AS numeric), CAST(:role AS text)
                    )
                    """
                ),
                {
                    "m": date(2026, 11, 1),
                    "pct": Decimal("0"),
                    "role": f"role_{suffix}",
                },
            ).all()
            assert len(util) == 1
            assert util[0].employee_id == emp_id
            assert util[0].period == date(2026, 11, 1)
            assert util[0].hours == Decimal("6.00")
            assert util[0].utilization_pct == Decimal("3.8")

            # Тот же человек, но порог 50% — пусто.
            assert db.execute(
                text(
                    """
                    SELECT count(*) FROM fn_utilization_search(
                        NULL::date, CAST(:pct AS numeric), CAST(:role AS text)
                    )
                    """
                ),
                {"pct": Decimal("50"), "role": f"role_{suffix}"},
            ).scalar_one() == 0
        finally:
            db.rollback()
            if emp_id is not None:
                db.execute(
                    text("DELETE FROM fact_hours WHERE employee_id = :emp"),
                    {"emp": emp_id},
                )
                db.execute(text("DELETE FROM rates WHERE employee_id = :emp"), {"emp": emp_id})
            if project_id is not None:
                db.execute(text("DELETE FROM fact_hours WHERE project_id = :pid"), {"pid": project_id})
                db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": project_id})
            if class_id is not None:
                db.execute(text("DELETE FROM project_class WHERE id = :cid"), {"cid": class_id})
            if emp_id is not None:
                db.execute(text("DELETE FROM employees WHERE id = :emp"), {"emp": emp_id})
            db.commit()
