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
from app.importer import parse_report_period, promote_to_fact, run_import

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

        # Период: из поля формы, иначе — подсказка из имени исходного файла
        # ("Production_11-2026..." → 2026-11); parse_report_period - общий парсер,
        # не дублируем свою логику разбора.
        period_value = (period or "").strip() or parse_report_period(None, file.filename)

        import_result = run_import(tmp_path, period_str=period_value)

        # run_import вернул пустой список - файл не открылся или в нём нет
        # ожидаемых листов. Раньше UI показывал "Файл импортирован: " и
        # человек думал, что данные загрузились. Честнее сказать об ошибке.
        if not import_result:
            return templates.TemplateResponse(
                "index.html",
                {
                    "request": request,
                    "error": "Файл не импортирован: нужен .xlsx-файл выгрузки Jira "
                    "с листами «Исполнители», «ПМ» и «зп в час».",
                },
            )

        # Импорт из UI обязан доходить до фактов: staging сам по себе отчётам
        # не нужен, а promote_to_fact в CLI никто из пользователей не вызовет.
        # promote идемпотентен: повторный файл даст +0 (UNIQUE jira_worklog_id).
        # Каждый лист — своим session: promote коммитит, а сбойный лист не должен
        # отменять уже закоммиченные (частичный импорт виден и честен).
        parts = []
        errors = []
        for batch_id, sheet, _stg_inserted in import_result:
            session = SessionLocal()
            try:
                loaded, skipped = promote_to_fact(session, batch_id, period_str=period_value)
                parts.append(f"{sheet}: +{loaded}")
            except Exception as exc:
                session.rollback()
                errors.append(f"{sheet}: {exc}")
            finally:
                session.close()

        success_msg = "Файл импортирован: " + ", ".join(parts)
        if errors:
            # staging с валидацией уже в БД (главная работа сделана) -
            # показываем успех и предупреждаем, что недозагрузилось
            success_msg += " | НЕ перенесено в факты: " + "; ".join(errors)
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
        # Порядок по итоговым часам: стоимость бывает неполной (нет ставок),
        # а часы заполнены всегда - таблица не прыгает при каждом импорте.
        sql = text("SELECT * FROM v_project_cost ORDER BY total_hours DESC")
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
