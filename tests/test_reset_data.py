"""Очистка бизнес-данных перед импортом нового файла.

Тест выполняется в транзакции с откатом: DELETE затрагивает реальные таблицы,
но после rollback рабочая БД остаётся нетронутой. Проверяем, что удаляются
все бизнес-таблицы, а календарь и классы проектов — нет.
"""
from uuid import uuid4

from sqlalchemy import text

from app.database import engine
from app.reset_data import reset_business_data

BUSINESS_TABLES = [
    "fact_hours",
    "rates",
    "absences",
    "allocation_rules",
    "projects",
    "employees",
    "import_batch",
    "stg_fact_hours",
    "stg_rates",
]


def test_reset_business_data_clears_business_keeps_calendar():
    suffix = uuid4().hex[:6]

    with engine.connect() as conn:
        trans = conn.begin()
        try:
            emp_id = conn.execute(
                text(
                    """
                    INSERT INTO employees (jira_login, full_name, email, role)
                    VALUES (:login, :name, :email, 'dev') RETURNING id
                    """
                ),
                {
                    "login": f"test_reset_{suffix}",
                    "name": "Тест Очистка",
                    "email": f"test_reset_{suffix}@example.com",
                },
            ).scalar_one()

            general_id = conn.execute(
                text(
                    "INSERT INTO projects (name, is_general) "
                    "VALUES (:n, true) RETURNING id"
                ),
                {"n": f"TestResetGeneral_{suffix}"},
            ).scalar_one()
            target_id = conn.execute(
                text("INSERT INTO projects (name) VALUES (:n) RETURNING id"),
                {"n": f"TestResetTarget_{suffix}"},
            ).scalar_one()

            conn.execute(
                text(
                    """
                    INSERT INTO rates
                        (employee_id, monthly_salary, norm_hours, valid_from)
                    VALUES (:emp, 100000, 168, DATE '2026-11-01')
                    """
                ),
                {"emp": emp_id},
            )
            # 2026-11-05 — рабочий четверг: триггер отсутствий не забракует.
            conn.execute(
                text(
                    """
                    INSERT INTO absences (employee_id, absence_type, absence_date)
                    VALUES (:emp, 'vacation', DATE '2026-11-05')
                    """
                ),
                {"emp": emp_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO allocation_rules
                        (general_project_id, target_project_id, weight_coefficient)
                    VALUES (:g, :t, 1.0)
                    """
                ),
                {"g": general_id, "t": target_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO fact_hours
                        (employee_id, project_id, work_date, hours_spent, jira_worklog_id)
                    VALUES (:emp, :prj, DATE '2026-11-05', 8, :hash)
                    """
                ),
                {"emp": emp_id, "prj": target_id, "hash": uuid4().hex},
            )
            batch_id = conn.execute(
                text(
                    """
                    INSERT INTO import_batch (file_name, sheet_name)
                    VALUES ('test.xlsx', 'Исполнители') RETURNING id
                    """
                )
            ).scalar_one()
            conn.execute(
                text(
                    """
                    INSERT INTO stg_fact_hours (batch_id, row_num, row_hash)
                    VALUES (:batch, 1, :hash)
                    """
                ),
                {"batch": batch_id, "hash": uuid4().hex},
            )

            calendar_before = conn.execute(
                text("SELECT count(*) FROM production_calendar")
            ).scalar_one()
            classes_before = conn.execute(
                text("SELECT count(*) FROM project_class")
            ).scalar_one()

            reset_business_data(conn)

            for table in BUSINESS_TABLES:
                count = conn.execute(
                    text(f"SELECT count(*) FROM {table}")
                ).scalar_one()
                assert count == 0, f"{table} не очищена: осталось {count}"

            assert (
                conn.execute(text("SELECT count(*) FROM production_calendar")).scalar_one()
                == calendar_before
            )
            assert (
                conn.execute(text("SELECT count(*) FROM project_class")).scalar_one()
                == classes_before
            )
        finally:
            trans.rollback()
