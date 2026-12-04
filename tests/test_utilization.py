
from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from database import SessionLocal
from main import app

client = TestClient(app)


def _cleanup(db, emp_id, proj_id):
    db.execute(text("DELETE FROM absences WHERE employee_id = :emp_id"), {"emp_id": emp_id})
    db.execute(text("DELETE FROM fact_hours WHERE employee_id = :emp_id"), {"emp_id": emp_id})
    if proj_id is not None:
        db.execute(text("DELETE FROM projects WHERE id = :proj_id"), {"proj_id": proj_id})
    db.execute(text("DELETE FROM employees WHERE id = :emp_id"), {"emp_id": emp_id})
    db.commit()


def test_utilization_spec_reference_50pct():
    """Эталон ТЗ: норма 160, болел 8 ч, списано 76 ч -> 76/(160-8) = 50.0%."""
    suffix = uuid4().hex[:6]
    login = f"test_u_{suffix}"

    r = client.post("/employees", json={
        "jira_login": login,
        "full_name": "Тест Утилизация",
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
                {"name": f"TestUtil_{suffix}"},
            ).scalar_one()

            # 76 ч детальных списаний на рабочие дни ноября
            # (CHECK work_hours_non_negative, поэтому все часы положительные)
            days = [
                (date(2026, 11, 9), Decimal("8.00")),
                (date(2026, 11, 10), Decimal("8.00")),
                (date(2026, 11, 12), Decimal("8.00")),
                (date(2026, 11, 13), Decimal("8.00")),
                (date(2026, 11, 16), Decimal("8.00")),
                (date(2026, 11, 17), Decimal("8.00")),
                (date(2026, 11, 18), Decimal("8.00")),
                (date(2026, 11, 19), Decimal("8.00")),
                (date(2026, 11, 20), Decimal("8.00")),
                (date(2026, 11, 23), Decimal("4.00")),
            ]
            db.execute(
                text("""
                    INSERT INTO fact_hours (project_id, employee_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:proj_id, :emp_id, :d, :h, :wl)
                """),
                [
                    {"proj_id": proj_id, "emp_id": emp_id, "d": d, "h": h,
                     "wl": f"wl_{suffix}_{i}"}
                    for i, (d, h) in enumerate(days)
                ],
            )

            # один день больничного: 2026-11-05, рабочий день календаря (8 ч)
            db.execute(
                text("""
                    INSERT INTO absences (employee_id, absence_type, absence_date)
                    VALUES (:emp_id, 'sick', :d)
                """),
                {"emp_id": emp_id, "d": date(2026, 11, 5)},
            )
            db.commit()

            row = db.execute(
                text("""
                    SELECT hours, norm_hours, absent_hours, available_hours,
                           source, utilization_pct
                    FROM v_utilization
                    WHERE employee_id = :emp_id AND period = DATE '2026-11-01'
                """),
                {"emp_id": emp_id},
            ).one()

            assert row.hours == Decimal("76.00")
            assert row.norm_hours == Decimal("160.00")   # ноябрь: 20 раб. дней x 8
            assert row.absent_hours == Decimal("8.00")   # день = work_hours календаря
            assert row.available_hours == Decimal("152.00")
            assert row.source == "worklog"
            assert row.utilization_pct == Decimal("50.0")
        finally:
            _cleanup(db, emp_id, proj_id)


def test_utilization_no_double_count_and_pm_status():
    """ПМ-сводка не складывается с worklog'ами (грабли Kalashova 116%);
    человек только с ПМ-строками получает source='pm_summary', а не сумму."""
    suffix = uuid4().hex[:6]

    with SessionLocal() as db:
        emp_ids = []
        proj_id = None
        try:
            proj_id = db.execute(
                text("INSERT INTO projects (name) VALUES (:name) RETURNING id"),
                {"name": f"TestUtilMix_{suffix}"},
            ).scalar_one()

            for i, (name, with_worklog) in enumerate(
                    (("Тест Микс", True), ("Тест ПМ", False))):
                emp_ids.append(db.execute(
                    text("""
                        INSERT INTO employees (jira_login, full_name, email, role)
                        VALUES (:login, :name, :email, 'dev') RETURNING id
                    """),
                    {"login": f"test_m_{suffix}_{i}", "name": name,
                     "email": f"test_m_{suffix}_{i}@example.com"},
                ).scalar_one())

            mixed_emp, pm_emp = emp_ids

            # mixed: 10 ч worklog + ПМ-сводка 168 ч за тот же месяц
            db.execute(
                text("""
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, period, hours_spent, jira_worklog_id)
                    VALUES
                        (:proj_id, :emp, DATE '2026-11-10', NULL, 10.00, :wl),
                        (:proj_id, :emp, NULL, DATE '2026-11-01', 168.00, :pm)
                """),
                {"proj_id": proj_id, "emp": mixed_emp,
                 "wl": f"wl_{suffix}_mix", "pm": f"pm_{suffix}_mix"},
            )
            # pm-only: только сводка
            db.execute(
                text("""
                    INSERT INTO fact_hours
                        (project_id, employee_id, work_date, period, hours_spent, jira_worklog_id)
                    VALUES
                        (:proj_id, :emp, NULL, DATE '2026-11-01', 168.00, :pm)
                """),
                {"proj_id": proj_id, "emp": pm_emp, "pm": f"pm_{suffix}_only"},
            )
            db.commit()

            mixed = db.execute(
                text("""
                    SELECT hours, source FROM v_utilization
                    WHERE employee_id = :emp AND period = DATE '2026-11-01'
                """),
                {"emp": mixed_emp},
            ).one()
            assert mixed.hours == Decimal("10.00")      # 10+168 = двойной счёт, его нет
            assert mixed.source == "worklog"

            pm_only = db.execute(
                text("""
                    SELECT hours, source FROM v_utilization
                    WHERE employee_id = :emp AND period = DATE '2026-11-01'
                """),
                {"emp": pm_emp},
            ).one()
            assert pm_only.hours == Decimal("168.00")   # оценка ПМ видна, но помечена
            assert pm_only.source == "pm_summary"
        finally:
            for emp_id in emp_ids:
                db.execute(text("DELETE FROM fact_hours WHERE employee_id = :emp_id"),
                           {"emp_id": emp_id})
                db.execute(text("DELETE FROM employees WHERE id = :emp_id"),
                           {"emp_id": emp_id})
            if proj_id is not None:
                db.execute(text("DELETE FROM fact_hours WHERE project_id = :proj_id"),
                           {"proj_id": proj_id})
                db.execute(text("DELETE FROM projects WHERE id = :proj_id"),
                           {"proj_id": proj_id})
            db.commit()
