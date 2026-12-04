"""
Тесты HTTP-слоя ставок (POST /rates, GET /rates/current, история).

Два урока, из-за которых здесь всё именно так:
  1. Дев-БД общая (uvicorn reload её держит), поэтому тестовые ставки
     живут в ИЗОЛИРОВАННОМ диапазоне дат 2035+ - не пересекутся ни с
     ноябрьскими ставками выгрузки, ни с прошлыми прогонами.
  2. Тест не должен зависеть от состояния БД: сотрудник создаётся новый
     (uuid-логин), ставки только свои, даты только свои => прогоняй N раз.
"""
from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

BASE = date(2035, 1, 1)  # полигон: 2035 год, сюда выгрузка и руки не дотянутся
D2 = date(2035, 3, 1)


def _emp() -> int:
    login = f"rt_{uuid4().hex[:8]}"
    r = client.post(
        "/employees",
        json={
            "jira_login": login,
            "full_name": "Тест Ставок",
            # .local отклоняет email-validator (reserved TLD) - только .com
            "email": f"{login}@example.com",
            "role": "тест",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _post(emp_id: int, salary: int, valid_from: date):
    return client.post(
        "/rates",
        json={
            "employee_id": emp_id,
            "monthly_salary": salary,
            "valid_from": valid_from.isoformat(),
        },
    )


def test_create_rate_201_and_generated_hourly():
    emp = _emp()
    r = _post(emp, 100000, BASE)
    assert r.status_code == 201, r.text
    body = r.json()
    assert float(body["hourly_rate"]) == round(100000 / 168, 4)  # GENERATED не врёт
    assert body["valid_to"] is None


def test_new_rate_closes_previous_by_one_day():
    emp = _emp()
    assert _post(emp, 100000, BASE).status_code == 201
    assert _post(emp, 120000, D2).status_code == 201
    hist = client.get(f"/rates/history/{emp}").json()
    assert len(hist) == 2
    first, second = hist
    assert first["valid_to"] == "2035-02-28"  # ровно d1..d2-1: без дырки и нахлёста
    assert second["valid_to"] is None
    assert float(second["monthly_salary"]) == 120000


def test_current_rate_respects_on_date():
    emp = _emp()
    _post(emp, 100000, BASE)
    _post(emp, 120000, D2)
    # в феврале действует ПЕРВАЯ (историю новая ставка не переписала)
    r = client.get(f"/rates/current/{emp}", params={"on_date": "2035-02-10"})
    assert float(r.json()["monthly_salary"]) == 100000
    # с 1 марта - вторая
    r = client.get(f"/rates/current/{emp}", params={"on_date": "2035-03-05"})
    assert float(r.json()["monthly_salary"]) == 120000


def test_conflicting_period_409():
    emp = _emp()
    assert _post(emp, 100000, BASE).status_code == 201
    # ставка с датой В ПРОШЛОЕ существующей открытой ставки = пересечение истории
    r = _post(emp, 90000, date(2034, 12, 1))
    assert r.status_code == 409, r.text
    assert "конфликт" in r.json()["detail"].lower()


def test_same_valid_from_idempotent():
    emp = _emp()
    assert _post(emp, 100000, BASE).status_code == 201
    assert _post(emp, 100000, BASE).status_code == 201  # не 409 и не 500
    hist = client.get(f"/rates/history/{emp}").json()
    assert len(hist) == 1  # и не дубль


def test_salary_negative_422():
    emp = _emp()
    assert _post(emp, -100, BASE).status_code == 422


def test_employee_not_found_404():
    assert _post(999999, 100000, BASE).status_code == 404


def test_current_rate_missing_404():
    emp = _emp()  # сотрудник без ставок
    assert client.get(f"/rates/current/{emp}").status_code == 404
