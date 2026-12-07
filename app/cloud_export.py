"""Выгрузка справочников в Nextcloud по WebDAV.

Пользователь вводит логин и пароль Nextcloud на главной странице; они живут
только в памяти запроса и не сохраняются ни в БД, ни в логах. Для аккаунтов
с двухфакторной аутентификацией Nextcloud вместо обычного пароля нужен
«пароль приложения» (Settings → Security → App passwords).

Три файла (отдельные XLSX, как выбрано в UI), имя включает дату выгрузки:
    Справочник_отсутствий_YYYY-MM-DD.xlsx          — absences + employees
    Соответствие_общих_проектов_YYYY-MM-DD.xlsx    — allocation_rules + projects
    Справочник_ЗП_YYYY-MM-DD.xlsx                  — rates + employees (история ставок)

Куда кладём: {NEXTCLOUD_URL}/remote.php/dav/files/{login}/{folder}/{file}.
Папку по умолчанию можно переопределить полем формы (например, если
общая папка подключена у пользователя под другим путём).
"""
from __future__ import annotations

import os
from datetime import date
from io import BytesIO
from urllib.parse import quote

import httpx
import pandas as pd
from openpyxl.utils import get_column_letter
from sqlalchemy import text
from sqlalchemy.orm import Session

DEFAULT_BASE_URL = "https://nextcloud.neuro.net"
DEFAULT_FOLDER = "/PMO Calculator"

# Базовые имена файлов; фактическое имя дополняется датой выгрузки.
ABSENCES_FILE_STEM = "Справочник_отсутствий"
ALLOCATION_FILE_STEM = "Соответствие_общих_проектов"
RATES_FILE_STEM = "Справочник_ЗП"

# Имена без даты (для обратной совместимости/ссылок в коде).
ABSENCES_FILE = f"{ABSENCES_FILE_STEM}.xlsx"
ALLOCATION_FILE = f"{ALLOCATION_FILE_STEM}.xlsx"
RATES_FILE = f"{RATES_FILE_STEM}.xlsx"


def _dated_name(stem: str, export_date: date | None = None) -> str:
    d = (export_date or date.today()).isoformat()
    return f"{stem}_{d}.xlsx"

ABSENCE_TYPE_RU = {
    "vacation": "отпуск",
    "sick": "больничный",
    "time_off": "отгул",
}

XLSX_MIME = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


class CloudUploadError(RuntimeError):
    """Ошибка сборки/загрузки с уже загруженными файлами (для частичного успеха)."""

    def __init__(self, message: str, uploaded: list[str] | None = None):
        super().__init__(message)
        self.uploaded = uploaded or []


def _xlsx(headers: list[str], rows: list[tuple], sheet_name: str) -> bytes:
    """Собирает XLSX в память: DataFrame -> BytesIO (без временных файлов)."""
    df = pd.DataFrame(rows, columns=headers)
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_name)
        ws = writer.sheets[sheet_name]
        for idx, column in enumerate(df.columns, start=1):
            values = [str(v) for v in df[column].tolist()]
            width = max([len(str(column)), *[len(v) for v in values]]) + 2
            ws.column_dimensions[get_column_letter(idx)].width = min(max(width, 12), 50)
    return buf.getvalue()


def _absences_xlsx(session: Session) -> bytes:
    rows = session.execute(
        text(
            """
            SELECT e.jira_login,
                   e.full_name,
                   a.absence_type,
                   a.absence_date
            FROM absences a
            JOIN employees e ON e.id = a.employee_id
            ORDER BY e.full_name, a.absence_date
            """
        )
    ).all()
    data = [
        (
            r.jira_login,
            r.full_name,
            ABSENCE_TYPE_RU.get(r.absence_type, r.absence_type),
            r.absence_date.isoformat(),
        )
        for r in rows
    ]
    return _xlsx(
        ["Логин Jira", "Сотрудник", "Тип отсутствия", "Дата"],
        data,
        "Отсутствия",
    )


def _allocation_xlsx(session: Session) -> bytes:
    rows = session.execute(
        text(
            """
            SELECT gp.name AS general_project,
                   tp.name AS target_project,
                   r.weight_coefficient
            FROM allocation_rules r
            JOIN projects gp ON gp.id = r.general_project_id
            JOIN projects tp ON tp.id = r.target_project_id
            ORDER BY gp.name, r.weight_coefficient DESC, tp.name
            """
        )
    ).all()
    data = [
        (r.general_project, r.target_project, float(r.weight_coefficient))
        for r in rows
    ]
    return _xlsx(
        ["Общий проект", "Целевой проект", "Вес"],
        data,
        "Общие проекты",
    )


def _rates_xlsx(session: Session) -> bytes:
    rows = session.execute(
        text(
            """
            SELECT e.jira_login,
                   e.full_name,
                   r.monthly_salary,
                   r.norm_hours,
                   r.hourly_rate,
                   r.valid_from,
                   r.valid_to
            FROM rates r
            JOIN employees e ON e.id = r.employee_id
            ORDER BY e.full_name, r.valid_from
            """
        )
    ).all()
    data = [
        (
            r.jira_login,
            r.full_name,
            float(r.monthly_salary),
            float(r.norm_hours),
            float(r.hourly_rate),
            r.valid_from.isoformat(),
            r.valid_to.isoformat() if r.valid_to else "",
        )
        for r in rows
    ]
    return _xlsx(
        [
            "Логин Jira",
            "Сотрудник",
            "Оклад, ₽",
            "Норма часов",
            "Ставка, ₽/ч",
            "Действует с",
            "Действует по",
        ],
        data,
        "Ставки",
    )


def build_reference_files(
    session: Session, export_date: date | None = None
) -> dict[str, bytes]:
    """Три XLSX-справочника в памяти: имя файла -> содержимое (с датой выгрузки)."""
    return {
        _dated_name(ABSENCES_FILE_STEM, export_date): _absences_xlsx(session),
        _dated_name(ALLOCATION_FILE_STEM, export_date): _allocation_xlsx(session),
        _dated_name(RATES_FILE_STEM, export_date): _rates_xlsx(session),
    }


def _upload_error(resp: httpx.Response, filename: str, folder: str) -> str:
    if resp.status_code in (401, 403):
        return (
            "Неверный логин или пароль (либо нет прав на папку). "
            "Для аккаунтов с 2FA нужен пароль приложения Nextcloud."
        )
    if resp.status_code == 404:
        return (
            f"Папка «{folder}» не найдена для этого логина. "
            "Проверьте путь в поле «Папка»."
        )
    if resp.status_code == 409:
        return (
            f"Не удалось записать в «{folder}»: папка не существует "
            "или файл занят. Проверьте путь."
        )
    body = (resp.text or "").strip().replace("\n", " ")[:200]
    return f"HTTP {resp.status_code} при загрузке «{filename}»: {body}"


def upload_to_nextcloud(
    login: str,
    password: str,
    folder: str,
    files: dict[str, bytes],
    *,
    base_url: str | None = None,
    client: httpx.Client | None = None,
    timeout: float = 60.0,
) -> list[str]:
    """PUT каждого файла в WebDAV-папку. Возвращает имена загруженных файлов."""
    login = (login or "").strip()
    folder = (folder or "").strip().strip("/")
    if not login:
        raise CloudUploadError("Укажите логин Nextcloud.")
    if not password:
        raise CloudUploadError("Укажите пароль Nextcloud (или пароль приложения).")

    base = (base_url or os.getenv("NEXTCLOUD_URL", DEFAULT_BASE_URL)).rstrip("/")
    prefix = f"{base}/remote.php/dav/files/{quote(login, safe='')}"
    if folder:
        prefix += "/" + quote(folder, safe="/")

    own_client = client is None
    if own_client:
        client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "practice07-pmo-calculator"},
        )

    uploaded: list[str] = []
    errors: list[str] = []
    try:
        for filename, content in files.items():
            url = f"{prefix}/{quote(filename, safe='')}"
            try:
                resp = client.put(
                    url,
                    content=content,
                    headers={"Content-Type": XLSX_MIME},
                    auth=(login, password),
                )
            except httpx.HTTPError as exc:
                errors.append(f"«{filename}»: сеть недоступна ({exc.__class__.__name__})")
                continue
            if resp.status_code in (200, 201, 204):
                uploaded.append(filename)
            else:
                errors.append(_upload_error(resp, filename, folder))
    finally:
        if own_client and client is not None:
            client.close()

    if errors:
        raise CloudUploadError("; ".join(errors), uploaded=uploaded)
    return uploaded

