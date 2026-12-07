"""Регрессия на импорт через UI.

Баг: если период не введён вручную, UI брал подсказку из имени файла
(`Production_11-2026.xlsx`) и передавал в импорт объект `date`. Старый
`parse_report_period` вызывал у него `.strip()` -> "'datetime.date' object
has no attribute 'strip'", и ни один лист не доходил до фактов.

Второй слой: на чистой БД пуст справочник `employees`, поэтому валидация
бракует все строки (`assignee: нет в employees`). UI-импорт должен сам
пополнить справочник из выгрузки, иначе пользователь видит `+0`.

Третий слой: в листе «зп в час» есть люди без worklog'ов; их тоже нужно
занести в справочник, иначе их ставки не переносятся.
"""
import io
from uuid import uuid4

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import text

from app import ui as ui_module
from app.database import engine
from main import app

client = TestClient(app)

FACT_HEADERS = [
    "дата списания времени",
    "исполнитель",
    "роль",
    "название проекта",
    "классификация проекта",
    "ключ задачи",
    "затрачено (ч)",
]


def _workbook(login: str, rate_only_login: str, project: str) -> bytes:
    wb = Workbook()

    ws = wb.active
    ws.title = "Исполнители"
    ws.append(FACT_HEADERS)
    ws.append(["2026-11-05", login, "dev", project, "internal", "TEST-1", "8"])

    ws = wb.create_sheet("ПМ")
    ws.append(FACT_HEADERS)
    ws.append(["2026-11-06", login, "dev", project, "internal", "TEST-2", "4"])

    ws = wb.create_sheet("зп в час")
    ws.append(["assignee", "role", "зп", "стоимость 1 часа"])
    ws.append([login, "dev", "100000", "600"])
    # Этот сотрудник есть только в листе ставок - не в трудозатратах.
    ws.append([rate_only_login, "pm", "120000", "720"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cleanup(batch_max: int, logins: list[str], project: str) -> None:
    with engine.begin() as conn:
        project_id = conn.execute(
            text("SELECT id FROM projects WHERE name = :name"), {"name": project}
        ).scalar()
        if project_id is not None:
            conn.execute(
                text("DELETE FROM fact_hours WHERE project_id = :pid"),
                {"pid": project_id},
            )
        conn.execute(
            text("DELETE FROM stg_fact_hours WHERE batch_id > :b"), {"b": batch_max}
        )
        conn.execute(
            text("DELETE FROM stg_rates WHERE batch_id > :b"), {"b": batch_max}
        )
        conn.execute(
            text("DELETE FROM import_batch WHERE id > :b"), {"b": batch_max}
        )
        for login in logins:
            conn.execute(
                text(
                    "DELETE FROM rates WHERE employee_id IN "
                    "(SELECT id FROM employees WHERE jira_login = :login)"
                ),
                {"login": login},
            )
            conn.execute(
                text("DELETE FROM employees WHERE jira_login = :login"),
                {"login": login},
            )
        if project_id is not None:
            conn.execute(
                text("DELETE FROM projects WHERE id = :pid"), {"pid": project_id}
            )


def test_import_ui_date_from_filename_and_autoseed_employees():
    suffix = uuid4().hex[:6]
    login = f"test_import_{suffix}"
    rate_only_login = f"test_import_rate_{suffix}"
    project = f"TestImportProject_{suffix}"
    logins = [login, rate_only_login]

    with engine.begin() as conn:
        batch_max = conn.execute(text("SELECT coalesce(max(id), 0) FROM import_batch")).scalar()
        # На чистой БД сотрудников ещё нет; если остались от прошлого прогона - убираем.
        for item in logins:
            conn.execute(text("DELETE FROM employees WHERE jira_login = :l"), {"l": item})

    try:
        response = client.post(
            "/import",
            # Период в форму НЕ передаём: UI возьмёт его из имени файла
            # и раньше отдавал в импорт как date.
            files={
                "file": (
                    "Production_11-2026.xlsx",
                    _workbook(login, rate_only_login, project),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            data={"period": ""},
        )

        assert response.status_code == 200
        assert "НЕ перенесено" not in response.text
        assert "Исполнители: +1" in response.text
        assert "ПМ: +1" in response.text
        assert "rates: +2" in response.text

        with engine.begin() as conn:
            employees = conn.execute(
                text(
                    "SELECT jira_login FROM employees "
                    "WHERE jira_login = ANY(:logins)"
                ),
                {"logins": logins},
            ).scalars().all()
            assert set(employees) == set(logins), "импорт не пополнил справочник"

            facts = conn.execute(
                text(
                    "SELECT count(*) FROM fact_hours f "
                    "JOIN projects p ON p.id = f.project_id "
                    "WHERE p.name = :name"
                ),
                {"name": project},
            ).scalar_one()
            assert facts == 2

            rates = conn.execute(
                text(
                    "SELECT count(*) FROM rates r "
                    "JOIN employees e ON e.id = r.employee_id "
                    "WHERE e.jira_login = ANY(:logins)"
                ),
                {"logins": logins},
            ).scalar_one()
            assert rates == 2
    finally:
        _cleanup(batch_max, logins, project)


def test_import_ui_replace_calls_reset(monkeypatch):
    suffix = uuid4().hex[:6]
    login = f"test_import_{suffix}"
    rate_only_login = f"test_import_rate_{suffix}"
    project = f"TestImportProject_{suffix}"
    logins = [login, rate_only_login]

    with engine.begin() as conn:
        batch_max = conn.execute(text("SELECT coalesce(max(id), 0) FROM import_batch")).scalar()
        for item in logins:
            conn.execute(text("DELETE FROM employees WHERE jira_login = :l"), {"l": item})

    calls: list[bool] = []
    monkeypatch.setattr(ui_module, "reset_business_data", lambda: calls.append(True))

    try:
        response = client.post(
            "/import",
            files={
                "file": (
                    "Production_11-2026.xlsx",
                    _workbook(login, rate_only_login, project),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            data={"period": "2026-11", "replace": "on"},
        )

        assert response.status_code == 200
        assert calls == [True], "галочка «Заменить» не вызвала очистку"
        assert "Файл импортирован" in response.text
    finally:
        _cleanup(batch_max, logins, project)


def test_import_ui_replace_invalid_file_keeps_data(monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(ui_module, "reset_business_data", lambda: calls.append(True))

    response = client.post(
        "/import",
        files={
            "file": (
                "broken.xlsx",
                b"not an excel file",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"replace": "on"},
    )

    assert response.status_code == 200
    assert "Старые данные не удалены" in response.text
    assert calls == [], "битый файл не должен очищать БД"
