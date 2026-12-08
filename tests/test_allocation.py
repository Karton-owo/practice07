"""K1: аллокация часов и денег общего проекта по вычисленным весам.

Сценарий:
    G (общий, 10 ч) --> A (свои 5 ч)  --> вес 0.25
                    --> B (свои 15 ч) --> вес 0.75
    ставка 100 ₽/ч. Веса в allocation_rules (0.6/0.4) намеренно не совпадают
    с расчётными: с 0012 отчёт берёт вес из собственных часов целей.

Ожидания:
    A: own 5 + from_general 2.5 = 7.5 ч, 500 + 250 = 750 ₽
    B: own 15 + from_general 7.5 = 22.5 ч, 1500 + 750 = 2250 ₽
    G в v_project_cost отсутствует (иначе двойной счёт),
    но виден в v_allocation_status со статусом 'ok'.
    Сумма total_hours по A/B = 30 = сумма fact_hours по A/B/G.

Второй тест: общий проект без правил НЕ теряется — остаётся в витрине
со своими часами, а v_allocation_status честно показывает 'no_rules'.
"""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from app.database import SessionLocal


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
            "login": f"test_alloc_{suffix}",
            "name": "Тест Аллокация",
            "email": f"test_alloc_{suffix}@example.com",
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


def _cleanup(db, emp_id: int, project_ids: list[int]) -> None:
    # Правила удаляем одной транзакцией до проектов: deferred-триггер увидит
    # на COMMIT уже пустой справочник и не потребует суммы весов.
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


def test_general_project_split_and_hours_invariant():
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        project_ids: list[int] = []
        try:
            emp_id = _insert_employee(db, suffix)
            g = _insert_project(db, f"TestGeneral_{suffix}", is_general=True)
            a = _insert_project(db, f"TestTargetA_{suffix}")
            b = _insert_project(db, f"TestTargetB_{suffix}")
            project_ids = [g, a, b]

            # Веса вставляются двумя строками в одной транзакции: deferred
            # constraint trigger проверяет сумму только на COMMIT.
            db.execute(
                text(
                    """
                    INSERT INTO allocation_rules
                        (general_project_id, target_project_id, weight_coefficient)
                    VALUES
                        (:g, :a, 0.6),
                        (:g, :b, 0.4)
                    """
                ),
                {"g": g, "a": a, "b": b},
            )

            # 100 ₽/ч: оклад 100, норма 1 ч. valid_to задан явно — триггер
            # закрытия ставок здесь не участвует.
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

            g_fact = db.execute(
                text(
                    """
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:pid, :emp, DATE '2026-11-10', 10.00, :wl)
                    RETURNING id
                    """
                ),
                {"pid": g, "emp": emp_id, "wl": f"wl_alloc_g_{suffix}"},
            ).scalar_one()
            db.execute(
                text(
                    """
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:pid, :emp, DATE '2026-11-12', 5.00, :wl)
                    """
                ),
                {"pid": a, "emp": emp_id, "wl": f"wl_alloc_a_{suffix}"},
            )
            db.execute(
                text(
                    """
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:pid, :emp, DATE '2026-11-13', 15.00, :wl)
                    """
                ),
                {"pid": b, "emp": emp_id, "wl": f"wl_alloc_b_{suffix}"},
            )
            db.commit()

            # Статус справочника весов.
            status = db.execute(
                text(
                    "SELECT rule_count, weight_sum, status "
                    "FROM v_allocation_status WHERE project_id = :pid"
                ),
                {"pid": g},
            ).one()
            assert status.rule_count == 2
            assert status.weight_sum == Decimal("1.0000")
            assert status.status == "ok"

            # A: 5 своих + 2.5 из общего пула (вес 5 / 20 = 0.25).
            row_a = db.execute(
                text("SELECT * FROM v_project_cost WHERE project_id = :pid"),
                {"pid": a},
            ).one()
            assert row_a.own_hours == Decimal("5.00")
            assert row_a.hours_from_general == Decimal("2.50")
            assert row_a.total_hours == Decimal("7.50")
            assert row_a.own_cost == Decimal("500.00")
            assert row_a.cost_from_general == Decimal("250.00")
            assert row_a.total_cost == Decimal("750.00")

            # B: 15 своих + 7.5 из общего пула (вес 15 / 20 = 0.75).
            row_b = db.execute(
                text("SELECT * FROM v_project_cost WHERE project_id = :pid"),
                {"pid": b},
            ).one()
            assert row_b.own_hours == Decimal("15.00")
            assert row_b.hours_from_general == Decimal("7.50")
            assert row_b.total_hours == Decimal("22.50")
            assert row_b.own_cost == Decimal("1500.00")
            assert row_b.cost_from_general == Decimal("750.00")
            assert row_b.total_cost == Decimal("2250.00")

            # G со status='ok' из витрины исключён — его часы уже в A и B.
            assert db.execute(
                text("SELECT count(*) FROM v_project_cost WHERE project_id = :pid"),
                {"pid": g},
            ).scalar_one() == 0

            # Уровень факта: строка G размножилась ровно на две цели.
            allocated = db.execute(
                text(
                    """
                    SELECT project_id, allocated_hours, allocated_cost, is_allocated
                    FROM v_fact_cost_allocated
                    WHERE fact_id = :fid
                    ORDER BY project_id
                    """
                ),
                {"fid": g_fact},
            ).all()
            assert len(allocated) == 2
            by_project = {r.project_id: r for r in allocated}
            assert by_project[a].allocated_hours == Decimal("2.50")
            assert by_project[a].allocated_cost == Decimal("250.00")
            assert by_project[b].allocated_hours == Decimal("7.50")
            assert by_project[b].allocated_cost == Decimal("750.00")
            assert all(r.is_allocated for r in allocated)

            # Инвариант: сумма витрины = сумма фактов по этим проектам.
            total_view = db.execute(
                text(
                    "SELECT COALESCE(sum(total_hours), 0) FROM v_project_cost "
                    "WHERE project_id IN (:g, :a, :b)"
                ),
                {"g": g, "a": a, "b": b},
            ).scalar_one()
            total_fact = db.execute(
                text(
                    "SELECT COALESCE(sum(hours_spent), 0) FROM fact_hours "
                    "WHERE project_id IN (:g, :a, :b)"
                ),
                {"g": g, "a": a, "b": b},
            ).scalar_one()
            assert total_view == Decimal("30.00")
            assert total_view == total_fact
        finally:
            db.rollback()
            if emp_id is not None:
                _cleanup(db, emp_id, project_ids)


def test_general_project_without_rules_stays_in_report():
    """Fallback: нет весов -> общий проект остаётся обычной строкой витрины."""
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        emp_id = None
        project_ids: list[int] = []
        try:
            emp_id = _insert_employee(db, suffix)
            g = _insert_project(db, f"TestGeneralNoRules_{suffix}", is_general=True)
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
            db.execute(
                text(
                    """
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:pid, :emp, DATE '2026-11-10', 3.00, :wl)
                    """
                ),
                {"pid": g, "emp": emp_id, "wl": f"wl_norules_{suffix}"},
            )
            db.commit()

            status = db.execute(
                text("SELECT status, rule_count FROM v_allocation_status WHERE project_id = :pid"),
                {"pid": g},
            ).one()
            assert status.status == "no_rules"
            assert status.rule_count == 0

            row = db.execute(
                text("SELECT * FROM v_project_cost WHERE project_id = :pid"),
                {"pid": g},
            ).one()
            assert row.is_general is True
            assert row.own_hours == Decimal("3.00")
            assert row.hours_from_general == Decimal("0.00")
            assert row.total_hours == Decimal("3.00")
            assert row.total_cost == Decimal("300.00")
        finally:
            db.rollback()
            if emp_id is not None:
                _cleanup(db, emp_id, project_ids)
