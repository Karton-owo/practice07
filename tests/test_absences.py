"""
API отсутствий (L1): один день = одна строка, месяц фильтруется полуинтервалом.

Тесты пишут в дев-БД, как и остальные; за собой убирает autouse-фикстура
из conftest.py (удаляет employees с тестовыми префиксами, absences уходят
каскадом по FK).
"""
from uuid import uuid4

from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def _make_employee(suffix: str) -> int:
    login = f"test_abs_{suffix}"
    r = client.post(
        "/employees",
        json={
            "jira_login": login,
            "full_name": "Тест Отсутствие",
            "email": f"{login}@example.com",
            "role": "dev",
        },
    )
    assert r.status_code == 201
    return r.json()["id"]


def test_create_absence_and_filter_by_month():
    suffix = uuid4().hex[:6]
    emp_id = _make_employee(suffix)

    november = client.post(
        "/absences",
        json={
            "employee_id": emp_id,
            "absence_type": "vacation",
            "absence_date": "2026-11-05",
        },
    )
    assert november.status_code == 201
    body = november.json()
    assert body["absence_type"] == "vacation"
    assert body["absence_date"] == "2026-11-05"

    # Отсутствие в соседнем месяце не должно попасть в выборку за ноябрь
    assert client.post(
        "/absences",
        json={
            "employee_id": emp_id,
            "absence_type": "sick",
            "absence_date": "2026-12-03",
        },
    ).status_code == 201

    r = client.get("/absences", params={"employee_id": emp_id, "month": "2026-11"})
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["absence_date"] == "2026-11-05"

    # Без фильтра по месяцу видны оба дня, по возрастанию даты
    r_all = client.get("/absences", params={"employee_id": emp_id})
    assert [row["absence_date"] for row in r_all.json()] == ["2026-11-05", "2026-12-03"]


def test_duplicate_day_is_conflict():
    suffix = uuid4().hex[:6]
    emp_id = _make_employee(suffix)
    payload = {
        "employee_id": emp_id,
        "absence_type": "time_off",
        "absence_date": "2026-11-10",
    }
    assert client.post("/absences", json=payload).status_code == 201

    # UNIQUE (employee_id, absence_date): второй раз - 409, а не дубль
    assert client.post("/absences", json=payload).status_code == 409


def test_unknown_absence_type_is_422():
    suffix = uuid4().hex[:6]
    emp_id = _make_employee(suffix)

    r = client.post(
        "/absences",
        json={
            "employee_id": emp_id,
            "absence_type": "day_off",  # нет в CHECK и в Literal
            "absence_date": "2026-11-11",
        },
    )
    assert r.status_code == 422


def test_unknown_employee_is_404():
    r = client.post(
        "/absences",
        json={
            "employee_id": 999_999_999,
            "absence_type": "sick",
            "absence_date": "2026-11-12",
        },
    )
    assert r.status_code == 404


def test_bad_month_format_is_422():
    r = client.get("/absences", params={"employee_id": 1, "month": "2026-13"})
    assert r.status_code == 422
