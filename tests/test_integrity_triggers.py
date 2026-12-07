"""K2: три триггера целостности.

1. trg_allocation_weights_sum — сумма весов по общему проекту = 1,
   проверка отложена до COMMIT (иначе 0.6 + 0.4 не вставить).
2. trg_rates_close_previous — новая открытая ставка закрывает предыдущую;
   вставка «назад» мимо открытой будущей ставки запрещена (23P01).
3. trg_absence_working_day — отсутствие только на рабочий день календаря.
"""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database import SessionLocal


def _suffix() -> str:
    return uuid4().hex[:6]


def _pgcode(exc: IntegrityError):
    return getattr(getattr(exc, "orig", None), "pgcode", None)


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
            "login": f"test_trg_{suffix}",
            "name": "Тест Триггер",
            "email": f"test_trg_{suffix}@example.com",
        },
    ).scalar_one()


def test_allocation_weights_checked_on_commit():
    suffix = _suffix()
    with SessionLocal() as db:
        project_ids: list[int] = []
        try:
            g = db.execute(
                text("INSERT INTO projects (name, is_general) VALUES (:n, true) RETURNING id"),
                {"n": f"TestTrigGeneral_{suffix}"},
            ).scalar_one()
            t1 = db.execute(
                text("INSERT INTO projects (name) VALUES (:n) RETURNING id"),
                {"n": f"TestTrigT1_{suffix}"},
            ).scalar_one()
            t2 = db.execute(
                text("INSERT INTO projects (name) VALUES (:n) RETURNING id"),
                {"n": f"TestTrigT2_{suffix}"},
            ).scalar_one()
            project_ids = [g, t1, t2]

            # 0.6 + 0.4 двумя INSERT: до COMMIT сумма 0.6, но проверка отложена.
            db.execute(
                text(
                    """
                    INSERT INTO allocation_rules
                        (general_project_id, target_project_id, weight_coefficient)
                    VALUES (:g, :t1, 0.6), (:g, :t2, 0.4)
                    """
                ),
                {"g": g, "t1": t1, "t2": t2},
            )
            db.commit()

            weight_sum = db.execute(
                text(
                    "SELECT sum(weight_coefficient) FROM allocation_rules "
                    "WHERE general_project_id = :g"
                ),
                {"g": g},
            ).scalar_one()
            assert weight_sum == 1

            # Убираем корректный набор, чтобы проверить нарушение.
            db.execute(
                text("DELETE FROM allocation_rules WHERE general_project_id = :g"),
                {"g": g},
            )
            db.commit()

            with pytest.raises(IntegrityError) as excinfo:
                db.execute(
                    text(
                        """
                        INSERT INTO allocation_rules
                            (general_project_id, target_project_id, weight_coefficient)
                        VALUES (:g, :t1, 0.6), (:g, :t2, 0.5)
                        """
                    ),
                    {"g": g, "t1": t1, "t2": t2},
                )
                # Ошибка возникает именно на COMMIT, а не на INSERT.
                db.commit()

            assert _pgcode(excinfo.value) == "23514"
            db.rollback()

            left = db.execute(
                text(
                    "SELECT count(*) FROM allocation_rules WHERE general_project_id = :g"
                ),
                {"g": g},
            ).scalar_one()
            assert left == 0
        finally:
            db.rollback()
            for pid in project_ids:
                db.execute(
                    text("DELETE FROM allocation_rules WHERE general_project_id = :pid"),
                    {"pid": pid},
                )
            for pid in project_ids:
                db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": pid})
            db.commit()


def test_new_open_rate_closes_previous_and_rejects_backfill():
    suffix = _suffix()
    with SessionLocal() as db:
        emp_id = None
        try:
            emp_id = _insert_employee(db, suffix)
            db.commit()

            db.execute(
                text(
                    """
                    INSERT INTO rates (employee_id, monthly_salary, valid_from, valid_to)
                    VALUES (:emp, 100000, DATE '2026-11-01', NULL)
                    """
                ),
                {"emp": emp_id},
            )
            db.commit()

            db.execute(
                text(
                    """
                    INSERT INTO rates (employee_id, monthly_salary, valid_from, valid_to)
                    VALUES (:emp, 120000, DATE '2026-12-01', NULL)
                    """
                ),
                {"emp": emp_id},
            )
            db.commit()

            rows = db.execute(
                text(
                    """
                    SELECT valid_from, valid_to, monthly_salary
                    FROM rates WHERE employee_id = :emp
                    ORDER BY valid_from
                    """
                ),
                {"emp": emp_id},
            ).all()
            assert len(rows) == 2
            assert rows[0].valid_from == date(2026, 11, 1)
            assert rows[0].valid_to == date(2026, 11, 30)
            assert rows[1].valid_from == date(2026, 12, 1)
            assert rows[1].valid_to is None

            # Ставка «в середину» при открытой будущей — отказ 23P01.
            with pytest.raises(IntegrityError) as excinfo:
                db.execute(
                    text(
                        """
                        INSERT INTO rates (employee_id, monthly_salary, valid_from, valid_to)
                        VALUES (:emp, 110000, DATE '2026-11-15', NULL)
                        """
                    ),
                    {"emp": emp_id},
                )
                db.commit()

            assert _pgcode(excinfo.value) == "23P01"
            db.rollback()

            still_two = db.execute(
                text("SELECT count(*) FROM rates WHERE employee_id = :emp"),
                {"emp": emp_id},
            ).scalar_one()
            assert still_two == 2
        finally:
            db.rollback()
            if emp_id is not None:
                db.execute(
                    text("DELETE FROM rates WHERE employee_id = :emp"), {"emp": emp_id}
                )
                db.execute(text("DELETE FROM employees WHERE id = :emp"), {"emp": emp_id})
                db.commit()


def test_absence_only_on_working_day():
    suffix = _suffix()
    with SessionLocal() as db:
        emp_id = None
        try:
            emp_id = _insert_employee(db, suffix)
            db.commit()

            # 2026-11-07 — суббота, в календаре is_working_day = false.
            with pytest.raises(IntegrityError) as excinfo:
                db.execute(
                    text(
                        """
                        INSERT INTO absences (employee_id, absence_type, absence_date)
                        VALUES (:emp, 'vacation', DATE '2026-11-07')
                        """
                    ),
                    {"emp": emp_id},
                )
                db.commit()

            assert _pgcode(excinfo.value) == "23514"
            db.rollback()

            # 2026-11-05 — рабочий четверг.
            db.execute(
                text(
                    """
                    INSERT INTO absences (employee_id, absence_type, absence_date)
                    VALUES (:emp, 'vacation', DATE '2026-11-05')
                    """
                ),
                {"emp": emp_id},
            )
            db.commit()

            saved = db.execute(
                text(
                    "SELECT absence_date FROM absences WHERE employee_id = :emp"
                ),
                {"emp": emp_id},
            ).scalar_one()
            assert saved == date(2026, 11, 5)
        finally:
            db.rollback()
            if emp_id is not None:
                db.execute(
                    text("DELETE FROM absences WHERE employee_id = :emp"), {"emp": emp_id}
                )
                db.execute(text("DELETE FROM employees WHERE id = :emp"), {"emp": emp_id})
                db.commit()
