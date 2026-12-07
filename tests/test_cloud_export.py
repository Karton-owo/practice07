"""Выгрузка трёх справочников в Nextcloud (WebDAV).

Сеть не трогаем: upload проверяется через httpx.MockTransport, а маршрут —
с подменённой функцией загрузки. Сборка XLSX идёт по реальной БД.
"""
import base64
from datetime import date
from io import BytesIO
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import text

from app import cloud_export
from app.cloud_export import (
    ABSENCES_FILE,
    ABSENCES_FILE_STEM,
    ALLOCATION_FILE,
    ALLOCATION_FILE_STEM,
    RATES_FILE,
    RATES_FILE_STEM,
    XLSX_MIME,
    CloudUploadError,
    _dated_name,
    build_reference_files,
    upload_to_nextcloud,
)
from app.database import SessionLocal
from main import app

client = TestClient(app)


def _suffix() -> str:
    return uuid4().hex[:6]


def _seed(suffix: str) -> tuple[int, list[int]]:
    """Сотрудник + ставка + отсутствие + общий проект с правилом."""
    with SessionLocal() as db:
        emp_id = db.execute(
            text(
                """
                INSERT INTO employees (jira_login, full_name, email, role)
                VALUES (:login, :name, :email, 'dev') RETURNING id
                """
            ),
            {
                "login": f"test_cloud_{suffix}",
                "name": "Тест Облако",
                "email": f"test_cloud_{suffix}@example.com",
            },
        ).scalar_one()

        db.execute(
            text(
                """
                INSERT INTO rates
                    (employee_id, monthly_salary, norm_hours, valid_from, valid_to)
                VALUES (:emp, 100000, 168, DATE '2026-11-01', DATE '2026-11-30')
                """
            ),
            {"emp": emp_id},
        )
        db.execute(
            text(
                """
                INSERT INTO absences (employee_id, absence_type, absence_date)
                VALUES (:emp, 'vacation', DATE '2026-11-05')
                """
            ),
            {"emp": emp_id},
        )

        g = db.execute(
            text("INSERT INTO projects (name, is_general) VALUES (:n, true) RETURNING id"),
            {"n": f"TestCloudGeneral_{suffix}"},
        ).scalar_one()
        t = db.execute(
            text("INSERT INTO projects (name) VALUES (:n) RETURNING id"),
            {"n": f"TestCloudTarget_{suffix}"},
        ).scalar_one()
        db.execute(
            text(
                """
                INSERT INTO allocation_rules
                    (general_project_id, target_project_id, weight_coefficient)
                VALUES (:g, :t, 1.0)
                """
            ),
            {"g": g, "t": t},
        )
        db.commit()
    return emp_id, [g, t]


def _cleanup(emp_id: int, project_ids: list[int]) -> None:
    with SessionLocal() as db:
        for pid in project_ids:
            db.execute(
                text("DELETE FROM allocation_rules WHERE general_project_id = :pid"),
                {"pid": pid},
            )
        for pid in project_ids:
            db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": pid})
        db.execute(text("DELETE FROM absences WHERE employee_id = :emp"), {"emp": emp_id})
        db.execute(text("DELETE FROM rates WHERE employee_id = :emp"), {"emp": emp_id})
        db.execute(text("DELETE FROM employees WHERE id = :emp"), {"emp": emp_id})
        db.commit()


def _rows(content: bytes, sheet_name: str) -> list[tuple]:
    wb = load_workbook(BytesIO(content), read_only=True)
    try:
        return list(wb[sheet_name].values)
    finally:
        wb.close()


def test_build_reference_files_three_xlsx():
    suffix = _suffix()
    emp_id, project_ids = _seed(suffix)
    export_date = date(2026, 12, 7)
    try:
        with SessionLocal() as db:
            files = build_reference_files(db, export_date=export_date)

        absences_name = _dated_name(ABSENCES_FILE_STEM, export_date)
        allocation_name = _dated_name(ALLOCATION_FILE_STEM, export_date)
        rates_name = _dated_name(RATES_FILE_STEM, export_date)
        assert set(files) == {absences_name, allocation_name, rates_name}

        absences = _rows(files[absences_name], "Отсутствия")
        assert absences[0] == ("Логин Jira", "Сотрудник", "Тип отсутствия", "Дата")
        assert any(
            row[1] == "Тест Облако"
            and row[2] == "отпуск"
            and row[3] == "2026-11-05"
            for row in absences[1:]
        )

        allocation = _rows(files[allocation_name], "Общие проекты")
        assert allocation[0] == ("Общий проект", "Целевой проект", "Вес")
        assert any(
            row[0] == f"TestCloudGeneral_{suffix}"
            and row[1] == f"TestCloudTarget_{suffix}"
            and float(row[2]) == 1.0
            for row in allocation[1:]
        )

        rates = _rows(files[rates_name], "Ставки")
        assert rates[0] == (
            "Логин Jira",
            "Сотрудник",
            "Оклад, ₽",
            "Норма часов",
            "Ставка, ₽/ч",
            "Действует с",
            "Действует по",
        )
        assert any(
            row[0] == f"test_cloud_{suffix}"
            and row[1] == "Тест Облако"
            and float(row[2]) == 100000.0
            and row[5] == "2026-11-01"
            and row[6] == "2026-11-30"
            for row in rates[1:]
        )
    finally:
        _cleanup(emp_id, project_ids)


def test_upload_webdav_urls_auth_and_content():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201)

    files = {
        ABSENCES_FILE: b"absences",
        ALLOCATION_FILE: b"allocation",
        RATES_FILE: b"rates",
    }
    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        uploaded = upload_to_nextcloud(
            "user@example.com",
            "secret",
            "/PMO Calculator",
            files,
            base_url="https://cloud.example",
            client=http_client,
        )

    assert uploaded == list(files)
    assert len(seen) == 3
    for request, (filename, content) in zip(seen, files.items()):
        assert request.method == "PUT"
        url = str(request.url)
        assert url.startswith(
            "https://cloud.example/remote.php/dav/files/user%40example.com/PMO%20Calculator/"
        )
        assert quote(filename, safe="") in url
        assert request.content == content
        assert request.headers["content-type"] == XLSX_MIME
        token = request.headers["authorization"].removeprefix("Basic ")
        assert base64.b64decode(token).decode() == "user@example.com:secret"


def test_upload_401_has_clear_message():
    transport = httpx.MockTransport(lambda request: httpx.Response(401))
    with httpx.Client(transport=transport) as http_client:
        with pytest.raises(CloudUploadError) as excinfo:
            upload_to_nextcloud(
                "user",
                "bad",
                "/PMO Calculator",
                {RATES_FILE: b"x"},
                base_url="https://cloud.example",
                client=http_client,
            )

    assert "логин или пароль" in str(excinfo.value)
    assert excinfo.value.uploaded == []


def test_index_page_has_cloud_button():
    response = client.get("/")
    assert response.status_code == 200
    assert 'action="/cloud/upload"' in response.text
    assert "Загрузить в облако" in response.text


def test_cloud_upload_route_reports_success(monkeypatch):
    suffix = _suffix()
    emp_id, project_ids = _seed(suffix)
    captured: dict = {}

    def fake_upload(login: str, password: str, folder: str, files: dict[str, bytes]):
        captured.update(
            login=login, password=password, folder=folder, files=files
        )
        return list(files)

    monkeypatch.setattr(cloud_export, "upload_to_nextcloud", fake_upload)

    try:
        response = client.post(
            "/cloud/upload",
            data={
                "cloud_login": "user@example.com",
                "cloud_password": "secret",
                "cloud_folder": "/PMO Calculator",
            },
        )

        assert response.status_code == 200
        assert "Загружено файлов: 3" in response.text
        assert captured["login"] == "user@example.com"
        assert captured["password"] == "secret"
        assert captured["folder"] == "/PMO Calculator"

        today = date.today()
        absences_name = _dated_name(ABSENCES_FILE_STEM, today)
        allocation_name = _dated_name(ALLOCATION_FILE_STEM, today)
        rates_name = _dated_name(RATES_FILE_STEM, today)
        assert set(captured["files"]) == {absences_name, allocation_name, rates_name}
        # имена должны быть подписаны датой
        assert all(today.isoformat() in name for name in captured["files"])

        rates = _rows(captured["files"][rates_name], "Ставки")
        assert any(
            row[0] == f"test_cloud_{suffix}" and row[1] == "Тест Облако"
            for row in rates[1:]
        )
    finally:
        _cleanup(emp_id, project_ids)
