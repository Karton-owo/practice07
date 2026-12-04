
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from database import SessionLocal
from main import app

client = TestClient(app)


def test_fact_cost_with_and_without_rate():
    suffix = uuid4().hex[:6]
    login = f"test_{suffix}"
    project_name = f"TestProject_{suffix}"

    r = client.post("/employees", json={
        "jira_login": login,
        "full_name": "Тест Ставка",
        "email": f"{login}@example.com",
        "role": "dev",
    })
    assert r.status_code == 201
    emp_id = r.json()["id"]

    with SessionLocal() as db:
        proj_id = None
        try:
            proj_id = db.execute(
                text("INSERT INTO projects (name) VALUES (:name) RETURNING id"),
                {"name": project_name},
            ).scalar_one()

            # Оклад 100 000 -> дробная ставка 595.2381 для проверки точности до копейки
            rate_row = db.execute(
                text("""
                    INSERT INTO rates (employee_id, monthly_salary, valid_from, valid_to)
                    VALUES (:emp_id, 100000, '2026-11-01', '2026-11-30')
                    RETURNING hourly_rate
                """),
                {"emp_id": emp_id},
            ).one()
            hourly_rate = rate_row.hourly_rate  # Decimal('595.2381')

            # 2 строки в ноябре (со ставкой) + 1 строка в октябре (без ставки)
            db.execute(
                text("""
                    INSERT INTO fact_hours (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES
                        (:proj_id, :emp_id, :nov_date_1, 10.25, :wl1),
                        (:proj_id, :emp_id, :nov_date_2,  4.50, :wl2),
                        (:proj_id, :emp_id, :oct_date,    5.00, :wl3)
                """),
                {
                    "proj_id": proj_id,
                    "emp_id": emp_id,
                    "nov_date_1": date(2026, 11, 10),
                    "nov_date_2": date(2026, 11, 20),
                    "oct_date": date(2026, 10, 15),
                    "wl1": f"wl_{suffix}_1",
                    "wl2": f"wl_{suffix}_2",
                    "wl3": f"wl_{suffix}_3",
                },
            )
            db.commit()

            # Сверяем построчный и суммарный cost в v_fact_cost копейка в копейку
            fact_rows = db.execute(
                text("""
                    SELECT hours_spent, hourly_rate, cost, has_rate
                    FROM v_fact_cost
                    WHERE employee_id = :emp_id AND has_rate IS TRUE
                """),
                {"emp_id": emp_id},
            ).all()

            assert len(fact_rows) == 2
            for row in fact_rows:
                assert row.cost == row.hours_spent * hourly_rate

            expected_exact_sum = sum(row.hours_spent * hourly_rate for row in fact_rows)
            actual_exact_sum = sum(row.cost for row in fact_rows)
            assert actual_exact_sum == expected_exact_sum

            expected_rubles = expected_exact_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            assert actual_exact_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) == expected_rubles

            # Проверяем строку без ставки
            fact_without_rate = db.execute(
                text("""
                    SELECT hours_spent, hourly_rate, cost, has_rate
                    FROM v_fact_cost
                    WHERE employee_id = :emp_id AND charge_date = :oct_date
                """),
                {"emp_id": emp_id, "oct_date": date(2026, 10, 15)},
            ).one()

            assert fact_without_rate.has_rate is False
            assert fact_without_rate.cost is None

            # Проверяем агрегацию в v_project_cost
            proj_cost = db.execute(
                text("""
                    SELECT own_hours, total_cost, hours_without_rate, rows_without_rate
                    FROM v_project_cost
                    WHERE project_id = :proj_id
                """),
                {"proj_id": proj_id},
            ).one()

            assert proj_cost.own_hours == Decimal("19.75")
            assert proj_cost.total_cost == expected_exact_sum
            assert proj_cost.total_cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) == expected_rubles
            assert proj_cost.hours_without_rate == Decimal("5.00")
            assert proj_cost.rows_without_rate == 1
        finally:
            db.rollback()
            if proj_id is not None:
                db.execute(text("DELETE FROM fact_hours WHERE project_id = :proj_id"), {"proj_id": proj_id})
                db.execute(text("DELETE FROM projects WHERE id = :proj_id"), {"proj_id": proj_id})
            db.execute(text("DELETE FROM rates WHERE employee_id = :emp_id"), {"emp_id": emp_id})
            db.execute(text("DELETE FROM employees WHERE id = :emp_id"), {"emp_id": emp_id})
            db.commit()
