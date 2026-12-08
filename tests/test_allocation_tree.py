"""0011: витрина v_project_cost_tree — группировка «общий → цели».

Сценарий как в test_allocation.py:
    G (общий, 10 ч) --0.6--> A (свои 5 ч)
                     --0.4--> B
    ставка 100 ₽/ч.

В дереве ожидаем:
    строка general: G, 10 ч пула, 2 цели, стоимость 1000 ₽;
    строка target A: вес 0.6, доля 6 ч, свои 5 ч, итого 11 ч / 1100 ₽;
    строка target B: вес 0.4, доля 4 ч, итого 4 ч / 400 ₽.

Второй тест: общий проект без правил не попадает в группу, а остаётся
обычной строкой plain с allocation_status='no_rules'.
"""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import SessionLocal
from main import app

client = TestClient(app)


def _insert_employee(db, suffix: str) -> int:
    return db.execute(
        text(
            """
            INSERT INTO employees (jira_login, full_name, email, role)
            VALUES (:login, :name, :email, 'dev')
            RETURNING id
            """
        ),
        {
            "login": f"test_alloc_tree_{suffix}",
            "name": "Тест Дерево",
            "email": f"test_alloc_tree_{suffix}@example.com",
        },
    ).scalar_one()


def _insert_project(db, name: str, is_general: bool = False) -> int:
    return db.execute(
        text(
            "INSERT INTO projects (name, is_general) "
            "VALUES (:name, :general) RETURNING id"
        ),
        {"name": name, "general": is_general},
    ).scalar_one()


def _insert_fact(db, project_id: int, employee_id: int, hours: str, key: str) -> None:
    db.execute(
        text(
            """
            INSERT INTO fact_hours
                (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
            VALUES (:pid, :emp, DATE '2026-11-10', :hours, :wl)
            """
        ),
        {"pid": project_id, "emp": employee_id, "hours": hours, "wl": key},
    )


def _cleanup(db, emp_id: int, project_ids: list[int]) -> None:
    for pid in project_ids:
        db.execute(
            text("DELETE FROM allocation_rules WHERE general_project_id = :pid"),
            {"pid": pid},
        )
    for pid in project_ids:
        db.execute(text("DELETE FROM fact_hours WHERE project_id = :pid"), {"pid": pid})
        db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": pid})
    db.execute(text("DELETE FROM rates WHERE employee_id = :emp"), {"emp": emp_id})
    db.execute(text("DELETE FROM employees WHERE id = :emp"), {"emp": emp_id})
    db.commit()


def test_tree_groups_general_and_targets():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        project_ids: list[int] = []
        try:
            emp_id = _insert_employee(db, suffix)
            g = _insert_project(db, f"test_alloc_tree_G_{suffix}", is_general=True)
            a = _insert_project(db, f"test_alloc_tree_A_{suffix}")
            b = _insert_project(db, f"test_alloc_tree_B_{suffix}")
            project_ids = [g, a, b]

            db.execute(
                text(
                    """
                    INSERT INTO allocation_rules
                        (general_project_id, target_project_id, weight_coefficient)
                    VALUES (:g, :a, 0.6), (:g, :b, 0.4)
                    """
                ),
                {"g": g, "a": a, "b": b},
            )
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
            _insert_fact(db, g, emp_id, "10.00", f"wl_tree_g_{suffix}")
            _insert_fact(db, a, emp_id, "5.00", f"wl_tree_a_{suffix}")
            db.commit()

            rows = db.execute(
                text(
                    "SELECT * FROM v_project_cost_tree "
                    "WHERE project_id IN (:g, :a, :b)"
                ),
                {"g": g, "a": a, "b": b},
            ).all()
            by_project = {}
            for row in rows:
                by_project.setdefault(row.project_id, []).append(row)

            general = by_project[g][0]
            assert general.row_type == "general"
            assert general.is_general is True
            assert general.target_count == 2
            assert general.weight_coefficient is None
            assert general.own_hours == Decimal("10.00")
            assert general.group_hours == Decimal("10.00")
            assert general.total_hours == Decimal("10.00")
            assert general.total_cost == Decimal("1000.00")
            assert general.sort_group == g

            target_a = by_project[a][0]
            assert target_a.row_type == "target"
            assert target_a.general_project_id == g
            assert target_a.general_project_name == f"test_alloc_tree_G_{suffix}"
            assert target_a.weight_coefficient == Decimal("0.6000")
            assert target_a.pair_hours == Decimal("6.00")
            assert target_a.own_hours == Decimal("5.00")
            assert target_a.hours_from_general == Decimal("6.00")
            assert target_a.total_hours == Decimal("11.00")
            assert target_a.total_cost == Decimal("1100.00")

            target_b = by_project[b][0]
            assert target_b.row_type == "target"
            assert target_b.weight_coefficient == Decimal("0.4000")
            assert target_b.pair_hours == Decimal("4.00")
            assert target_b.own_hours == Decimal("0.00")
            assert target_b.total_hours == Decimal("4.00")
            assert target_b.total_cost == Decimal("400.00")

            # Обычных строк по этим проектам нет: каждый попал в дерево.
            plain = db.execute(
                text(
                    "SELECT count(*) FROM v_project_cost_tree "
                    "WHERE row_type = 'plain' AND project_id IN (:g, :a, :b)"
                ),
                {"g": g, "a": a, "b": b},
            ).scalar_one()
            assert plain == 0
        finally:
            db.rollback()
            if emp_id is not None:
                _cleanup(db, emp_id, project_ids)


def test_report_and_allocation_pages_render_group():
    """HTML-регрессия: группа видна в /report/cost, правила — в /allocation."""
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        project_ids: list[int] = []
        try:
            emp_id = _insert_employee(db, suffix)
            g = _insert_project(db, f"test_alloc_tree_ui_G_{suffix}", is_general=True)
            a = _insert_project(db, f"test_alloc_tree_ui_A_{suffix}")
            b = _insert_project(db, f"test_alloc_tree_ui_B_{suffix}")
            project_ids = [g, a, b]

            db.execute(
                text(
                    """
                    INSERT INTO allocation_rules
                        (general_project_id, target_project_id, weight_coefficient)
                    VALUES (:g, :a, 0.6), (:g, :b, 0.4)
                    """
                ),
                {"g": g, "a": a, "b": b},
            )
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
            _insert_fact(db, g, emp_id, "10.00", f"wl_tree_ui_g_{suffix}")
            db.commit()

            report = client.get("/report/cost")
            assert report.status_code == 200
            assert f"test_alloc_tree_ui_G_{suffix}" in report.text
            assert f"test_alloc_tree_ui_A_{suffix}" in report.text
            assert f"test_alloc_tree_ui_B_{suffix}" in report.text
            assert "60.0%" in report.text and "40.0%" in report.text

            page = client.get("/allocation", params={"general_id": g})
            assert page.status_code == 200
            assert f"test_alloc_tree_ui_G_{suffix}" in page.text
            assert f"test_alloc_tree_ui_A_{suffix}" in page.text
            assert "Сохранить правила" in page.text
        finally:
            db.rollback()
            if emp_id is not None:
                _cleanup(db, emp_id, project_ids)


def test_allocation_page_marks_rules_and_unsets():
    """Формы /allocation: пометить общим, сохранить веса, снять пометку."""
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        g = _insert_project(db, f"test_alloc_ui_G_{suffix}")
        a = _insert_project(db, f"test_alloc_ui_A_{suffix}")
        b = _insert_project(db, f"test_alloc_ui_B_{suffix}")
        db.commit()

    try:
        response = client.post(
            "/allocation/general",
            data={"project_id": g},
            follow_redirects=False,
        )
        assert response.status_code == 303

        with SessionLocal() as db:
            assert db.execute(
                text("SELECT is_general FROM projects WHERE id = :pid"), {"pid": g}
            ).scalar_one() is True

        response = client.post(
            f"/allocation/{g}/rules",
            data={
                "target_id": [a, b],
                "weight": ["0.6", "0.4"],
            },
            follow_redirects=False,
        )
        assert response.status_code == 303

        with SessionLocal() as db:
            rules = db.execute(
                text(
                    "SELECT target_project_id, weight_coefficient "
                    "FROM allocation_rules WHERE general_project_id = :g "
                    "ORDER BY target_project_id"
                ),
                {"g": g},
            ).all()
        assert [(r.target_project_id, r.weight_coefficient) for r in rules] == [
            (a, Decimal("0.6000")),
            (b, Decimal("0.4000")),
        ]

        # Неверная сумма весов: форма возвращается с понятной ошибкой.
        bad = client.post(
            f"/allocation/{g}/rules",
            data={"target_id": [a, b], "weight": ["0.6", "0.3"]},
        )
        assert bad.status_code == 200
        assert "Сумма весов" in bad.text

        response = client.post(f"/allocation/{g}/unset", follow_redirects=False)
        assert response.status_code == 303
        with SessionLocal() as db:
            assert db.execute(
                text("SELECT is_general FROM projects WHERE id = :pid"), {"pid": g}
            ).scalar_one() is False
            assert db.execute(
                text(
                    "SELECT count(*) FROM allocation_rules "
                    "WHERE general_project_id = :g"
                ),
                {"g": g},
            ).scalar_one() == 0
    finally:
        with SessionLocal() as db:
            db.execute(
                text("DELETE FROM allocation_rules WHERE general_project_id = :g"),
                {"g": g},
            )
            for pid in (g, a, b):
                db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": pid})
            db.commit()


def test_general_without_rules_stays_plain():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        project_ids: list[int] = []
        try:
            emp_id = _insert_employee(db, suffix)
            g = _insert_project(db, f"test_alloc_tree_norules_{suffix}", is_general=True)
            project_ids = [g]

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
            _insert_fact(db, g, emp_id, "3.00", f"wl_tree_norules_{suffix}")
            db.commit()

            row = db.execute(
                text(
                    "SELECT * FROM v_project_cost_tree WHERE project_id = :pid"
                ),
                {"pid": g},
            ).one()
            assert row.row_type == "plain"
            assert row.is_general is True
            assert row.allocation_status == "no_rules"
            assert row.own_hours == Decimal("3.00")
            assert row.total_hours == Decimal("3.00")
            assert row.total_cost == Decimal("300.00")

            # Общий проект без весов остаётся в обычной таблице, но с явным
            # предупреждением — страница не должна падать на selectattr.
            page = client.get("/report/cost")
            assert page.status_code == 200
            assert "аллокация не настроена" in page.text
        finally:
            db.rollback()
            if emp_id is not None:
                _cleanup(db, emp_id, project_ids)
