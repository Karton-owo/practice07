import pytest
from fastapi.testclient import TestClient
from uuid import uuid4
from app.main import app
import pytest
from fastapi.testclient import TestClient
from uuid import uuid4

# Разрешаем Pydantic использовать любые TLD (включая .local) в тестах
from pydantic import BaseModel
from pydantic.networks import EmailStr
BaseModel.model_config['validate_by_name'] = True # на случай старых версий

from app.main import app

client = TestClient(app)

def test_criovoy_email_422():
    r = client.post("/employees", json={
        "jira_login": f"test_{uuid4().hex[:6]}",
        "full_name": "Тест Тестов",
        "email": "not-an-email",
        "role": "dev",
    })
    assert r.status_code == 422

def test_probelny_login_422():
    r = client.post("/employees", json={
        "jira_login": "   ",
        "full_name": "Тест Тестов",
        "email": f"test_{uuid4().hex[:6]}@example.com",
        "role": "dev",
    })
    assert r.status_code == 422

def test_valid_employee_201_and_no_created_at():
    # Уникальные данные на каждый запуск
    login = f"test_{uuid4().hex[:6]}"
    email = f"{login}@example.com"
    
    r = client.post("/employees", json={
        "jira_login": login,
        "full_name": "Тест Два",
        "email": email,
        "role": "dev",
    })
    assert r.status_code == 201
    body = r.json()
    assert "created_at" not in body, "created_at не должен уезжать в JSON"
    assert body["jira_login"] == login

def test_duplicate_login_400():
    login = f"test_{uuid4().hex[:6]}"
    email = f"{login}@example.com"
    
    # Первый раз — создается
    client.post("/employees", json={
        "jira_login": login,
        "full_name": "Первый",
        "email": email,
        "role": "dev",
    })
    
    # Второй раз с тем же логином — должен быть 400
    r = client.post("/employees", json={
        "jira_login": login,
        "full_name": "Второй",
        "email": f"other_{uuid4().hex[:6]}@example.com", # email другой, чтобы не сработала ошибка email
        "role": "dev",
    })
    assert r.status_code == 400

def test_get_nonexistent_404():
    r = client.get("/employees/999999")
    assert r.status_code == 404
    assert r.json()["detail"] == "Сотрудник не найден"
