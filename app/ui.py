"""
Веб-слой: форма загрузки Excel + отчётные страницы.

ВАЖНО (архитектура): это НЕ отдельное приложение. Здесь только APIRouter,
а единственный экземпляр FastAPI живёт в app/main.py - иначе получается
два приложения и вечный выбор "какой uvicorn запускать" (грабли с
command: в compose, помнишь?).

    /            - форма загрузки файла (POST -> импорт)
    /report/cost - таблица "Траты по проектам" (часы; деньги - после ставок)
    /report/util - утилизация (появится на днях 8-10)

JSON-API (сотрудники и т.д.) остаётся в app.main - для программ; страницы - для Марии.
"""
import os
import shutil
import tempfile

from fastapi import APIRouter, Form, Request, UploadFile, File
from fastapi.templating import Jinja2Templates
from sqlalchemy import text

from app.database import SessionLocal
from app.importer import run_import

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

# TODO(долг, писать в отчёт): UI вызывает run_import напрямую. Правильно -
# тонкий сервисный слой (app/services/import_service.py), чтобы веб не знал
# про детали импорта. Осознанный долг, не случайность.


@router.get("/")
def read_root(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@router.post("/import")
def upload_file(
    request: Request,
    file: UploadFile = File(...),
    period: str = Form(None),
):
    if not file or not file.filename:
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "error": "Не выбран файл!"},
        )

    tmp_path = ""
    try:
        # сохраняем во временный файл: НЕ доверяем file.filename как пути
        # (path traversal); importer сам решит, что это не xlsx, если что
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
            shutil.copyfileobj(file.file, tmp)
            tmp_path = tmp.name

        import_result = run_import(tmp_path)

        success_msg = f"Файл загружен! Результат импорта: {import_result}"
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "success": success_msg},
        )
    except Exception as e:
        # человеку - короткий текст, трейсбек - только в лог сервера
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "error": f"Ошибка импорта: {e}"},
        )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


@router.get("/report/cost")
def report_cost(request: Request):
    db = SessionLocal()
    try:
        sql = text("SELECT * FROM v_project_cost ORDER BY total_cost DESC NULLS LAST")
        result = db.execute(sql).fetchall()

        return templates.TemplateResponse(
            "report.html",
            {"request": request, "data": result},
        )
    finally:
        db.close()

@router.get("/report/util")
def report_util(request: Request):
    db = SessionLocal()
    try:
        rows = db.execute(text(
            "SELECT * FROM v_utilization ORDER BY utilization_pct DESC NULLS LAST"
        )).fetchall()
        return templates.TemplateResponse(
            "report_util.html", {"request": request, "data": rows})
    finally:
        db.close()
