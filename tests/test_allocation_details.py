"""0012: детали аллокации по весам из собственных часов целей.

Сценарий:
    G (общий, 10 ч) --> A (свои 5 ч)  --> вес 0.25
                    --> B (свои 15 ч) --> вес 0.75
    ставка 100 ₽/ч. В allocation_rules лежат устаревшие 0.6/0.4: отчёт
    должен использовать вычисленные веса, а не сохранённый снимок.

Проверяем:
    v_allocation_details: две пары, вычисленные веса, часы/деньги;
    v_project_cost_report: плоский список содержит и строку пула G, и цели;
    HTML: бейдж «↗ N проектов» и кликабельные «Часы из общих»;
    формы /allocation: пометить общим, сохранить цели, снять пометку.
"""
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
            "login": f"test_alloc_det_{suffix}",
            "name": "Тест Детали",
            "email": f"test_alloc_det_{suffix}@example.com",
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


def _cleanup(db, emp_id: int | None, project_ids: list[int]) -> None:
    for pid in project_ids:
        db.execute(
            text("DELETE FROM allocation_rules WHERE general_project_id = :pid"),
            {"pid": pid},
        )
    for pid in project_ids:
        db.execute(text("DELETE FROM fact_hours WHERE project_id = :pid"), {"pid": pid})
        db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": pid})
    if emp_id is not None:
        db.execute(text("DELETE FROM rates WHERE employee_id = :emp"), {"emp": emp_id})
        db.execute(text("DELETE FROM employees WHERE id = :emp"), {"emp": emp_id})
    db.commit()


def _make_group(db, suffix: str):
    emp_id = _insert_employee(db, suffix)
    g = _insert_project(db, f"test_alloc_det_G_{suffix}", is_general=True)
    a = _insert_project(db, f"test_alloc_det_A_{suffix}")
    b = _insert_project(db, f"test_alloc_det_B_{suffix}")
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
    _insert_fact(db, g, emp_id, "10.00", f"wl_det_g_{suffix}")
    _insert_fact(db, a, emp_id, "5.00", f"wl_det_a_{suffix}")
    _insert_fact(db, b, emp_id, "15.00", f"wl_det_b_{suffix}")
    db.commit()
    return emp_id, g, a, b


def test_details_and_flat_report_include_pool_and_targets():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        g = a = b = None
        project_ids: list[int] = []
        try:
            emp_id, g, a, b = _make_group(db, suffix)
            project_ids = [g, a, b]

            details = db.execute(
                text(
                    "SELECT * FROM v_allocation_details "
                    "WHERE general_project_id = :g ORDER BY target_project_id"
                ),
                {"g": g},
            ).all()
            assert len(details) == 2
            by_target = {row.target_project_id: row for row in details}

            row_a = by_target[a]
            assert row_a.general_project_name == f"test_alloc_det_G_{suffix}"
            assert row_a.weight_coefficient == Decimal("0.2500")
            assert row_a.pair_hours == Decimal("2.50")
            assert row_a.pair_cost == Decimal("250.00")
            assert row_a.group_hours == Decimal("10.00")
            assert row_a.target_count == 2
            assert row_a.target_own_hours == Decimal("5.00")
            assert row_a.target_total_hours == Decimal("7.50")
            assert row_a.target_total_cost == Decimal("750.00")

            row_b = by_target[b]
            assert row_b.weight_coefficient == Decimal("0.7500")
            assert row_b.pair_hours == Decimal("7.50")
            assert row_b.pair_cost == Decimal("750.00")
            assert row_b.target_own_hours == Decimal("15.00")
            assert row_b.target_total_hours == Decimal("22.50")

            report = db.execute(
                text(
                    "SELECT * FROM v_project_cost_report "
                    "WHERE project_id IN (:g, :a, :b)"
                ),
                {"g": g, "a": a, "b": b},
            ).all()
            by_project = {row.project_id: row for row in report}
            assert set(by_project) == {g, a, b}

            pool = by_project[g]
            assert pool.is_pool is True
            assert pool.target_count == 2
            assert pool.own_hours == Decimal("10.00")
            assert pool.total_hours == Decimal("10.00")
            assert pool.total_cost == Decimal("1000.00")

            target_a = by_project[a]
            assert target_a.is_pool is False
            assert target_a.own_hours == Decimal("5.00")
            assert target_a.hours_from_general == Decimal("2.50")
            assert target_a.total_hours == Decimal("7.50")

            target_b = by_project[b]
            assert target_b.total_hours == Decimal("22.50")
            assert target_b.total_cost == Decimal("2250.00")
        finally:
            db.rollback()
            if project_ids:
                _cleanup(db, emp_id, project_ids)


def test_report_html_has_drawer_hooks_and_allocation_json():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        g = a = b = None
        project_ids: list[int] = []
        try:
            emp_id, g, a, b = _make_group(db, suffix)
            project_ids = [g, a, b]

            page = client.get("/report/cost")
            assert page.status_code == 200
            assert "Стоимость проектов" in page.text
            assert "Собственные часы" in page.text
            assert "Часы из общих" in page.text
            assert "Итого часов" in page.text
            assert "Итого стоимость" in page.text

            # Плоская таблица: строка пула и строка цели с кнопками панели.
            assert f"test_alloc_det_G_{suffix}" in page.text
            assert f"test_alloc_det_A_{suffix}" in page.text
            assert f'data-open-general="{g}"' in page.text
            assert f'data-open-target="{a}"' in page.text
            assert "allocationDrawer" in page.text
            assert '"weight": 0.25' in page.text

            # Форма настройки доступна и показывает выбранный общий проект.
            settings = client.get("/allocation", params={"general_id": g})
            assert settings.status_code == 200
            assert f"test_alloc_det_G_{suffix}" in settings.text
            assert "Сохранить правила" in settings.text
        finally:
            db.rollback()
            if project_ids:
                _cleanup(db, emp_id, project_ids)


def test_general_without_rules_stays_flat_with_warning():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        g = None
        project_ids: list[int] = []
        try:
            emp_id = _insert_employee(db, suffix)
            g = _insert_project(db, f"test_alloc_det_norules_{suffix}", is_general=True)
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
            _insert_fact(db, g, emp_id, "3.00", f"wl_det_norules_{suffix}")
            db.commit()

            row = db.execute(
                text(
                    "SELECT * FROM v_project_cost_report WHERE project_id = :pid"
                ),
                {"pid": g},
            ).one()
            assert row.is_pool is False
            assert row.allocation_status == "no_rules"
            assert row.own_hours == Decimal("3.00")
            assert row.total_hours == Decimal("3.00")

            assert db.execute(
                text(
                    "SELECT count(*) FROM v_allocation_details "
                    "WHERE general_project_id = :g"
                ),
                {"g": g},
            ).scalar_one() == 0

            page = client.get("/report/cost")
            assert page.status_code == 200
            assert "аллокация не настроена" in page.text
        finally:
            db.rollback()
            if project_ids:
                _cleanup(db, emp_id, project_ids)


def test_allocation_forms_mark_rules_and_unset():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        g = _insert_project(db, f"test_alloc_det_ui_G_{suffix}")
        a = _insert_project(db, f"test_alloc_det_ui_A_{suffix}")
        b = _insert_project(db, f"test_alloc_det_ui_B_{suffix}")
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
            data={"target_id": [a, b]},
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
        # Целей нет — часы не писались, поэтому веса равные (0.5 / 0.5).
        assert [(r.target_project_id, r.weight_coefficient) for r in rules] == [
            (a, Decimal("0.5000")),
            (b, Decimal("0.5000")),
        ]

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
