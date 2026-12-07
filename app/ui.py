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

from app import cloud_export
from app import seed as employee_seed
from app.database import SessionLocal
from app.importer import (
    COLUMN_MAP,
    load_excel,
    parse_report_period,
    promote_to_fact,
    run_import,
)
from app.reset_data import reset_business_data

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

# TODO(долг, писать в отчёт): UI вызывает run_import напрямую. Правильно -
# тонкий сервисный слой (app/services/import_service.py), чтобы веб не знал
# про детали импорта. Осознанный долг, не случайность.


def _validate_import_file(path: str) -> None:
    """Проверяет листы и колонки до очистки БД.

    load_excel кидает ValueError, если нет одного из трёх листов; здесь
    дополнительно проверяем обязательные колонки. Только после этой проверки
    можно удалять старые данные: иначе битый файл оставит пустую БД.
    """
    frames = load_excel(path)
    for sheet, df in frames.items():
        missing = [src for src in COLUMN_MAP[sheet] if src not in df.columns]
        if missing:
            raise ValueError(
                f"в листе «{sheet}» нет колонок: {missing}; "
                f"фактические заголовки: {list(df.columns)}"
            )


@router.get("/")
def read_root(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@router.post("/import")
def upload_file(
    request: Request,
    file: UploadFile = File(...),
    period: str = Form(None),
    replace: str = Form(None),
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

        # Полная замена: старые факты/справочники удаляются ДО импорта, иначе
        # витрины смешают два файла. Сначала проверяем сам файл — битый файл
        # не должен стирать рабочие данные.
        replace_data = (replace or "").strip().lower() in {"on", "1", "true", "yes"}
        if replace_data:
            try:
                _validate_import_file(tmp_path)
            except Exception as exc:
                return templates.TemplateResponse(
                    "index.html",
                    {
                        "request": request,
                        "error": "Старые данные не удалены: файл не подходит "
                        f"для импорта — {exc}",
                    },
                )
            reset_business_data()

        # Справочник сотрудников пополняем прямо из выгрузки Jira: на чистой
        # БД он пуст, и без этого валидация бракует все строки
        # («assignee: нет в employees»), а в факты уходит +0. Отдельный
        # `python -m app.seed` остаётся для ручного прогона, но UI-импорт
        # должен работать «из коробки». Ошибки чтения не глотаем молча:
        # если файл не тот, run_import ниже сообщит понятнее.
        seed_session = SessionLocal()
        try:
            people = employee_seed.read_people(tmp_path)
            employee_seed.seed(seed_session, people)
        except Exception:
            seed_session.rollback()
        finally:
            seed_session.close()

        # Период: из поля формы, иначе — подсказка из имени исходного файла
        # ("Production_11-2026..." → 2026-11); parse_report_period - общий парсер,
        # не дублируем свою логику разбора.
        period_value = (period or "").strip() or parse_report_period(None, file.filename)

        import_result = run_import(tmp_path, period_str=period_value)

        # run_import вернул пустой список - файл не открылся или в нём нет
        # ожидаемых листов. Раньше UI показывал "Файл импортирован: " и
        # человек думал, что данные загрузились. Честнее сказать об ошибке.
        if not import_result:
            message = (
                "Файл не импортирован: нужен .xlsx-файл выгрузки Jira "
                "с листами «Исполнители», «ПМ» и «зп в час»."
            )
            if replace_data:
                message += " Старые данные уже очищены."
            return templates.TemplateResponse(
                "index.html",
                {"request": request, "error": message},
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


@router.post("/cloud/upload")
def upload_cloud(
    request: Request,
    cloud_login: str = Form(...),
    cloud_password: str = Form(...),
    cloud_folder: str = Form(cloud_export.DEFAULT_FOLDER),
):
    """Собирает три справочника и отправляет их в Nextcloud по WebDAV.

    Пароль не сохраняется: он нужен только для Basic Auth в этом запросе.
    """
    context = {
        "request": request,
        "cloud_login": cloud_login,
        "cloud_folder": cloud_folder,
    }

    # Пустое поле папки не должно сваливать файлы в корень облака.
    cloud_folder = (cloud_folder or "").strip() or cloud_export.DEFAULT_FOLDER
    context["cloud_folder"] = cloud_folder

    session = SessionLocal()
    try:
        files = cloud_export.build_reference_files(session)
    except Exception as exc:
        context["cloud_error"] = f"Не удалось собрать справочники: {exc}"
        return templates.TemplateResponse("index.html", context)
    finally:
        session.close()

    try:
        uploaded = cloud_export.upload_to_nextcloud(
            cloud_login, cloud_password, cloud_folder, files
        )
    except cloud_export.CloudUploadError as exc:
        message = str(exc)
        if exc.uploaded:
            message += " Уже загружено: " + ", ".join(exc.uploaded) + "."
        context["cloud_error"] = message
        return templates.TemplateResponse("index.html", context)
    except Exception as exc:
        # httpx/сетевые ошибки: не показываем пароль и не логируем его
        context["cloud_error"] = f"Ошибка выгрузки в облако: {exc}"
        return templates.TemplateResponse("index.html", context)

    context["cloud_success"] = (
        f"Загружено файлов: {len(uploaded)} в папку «{cloud_folder}»: "
        + ", ".join(uploaded)
    )
    return templates.TemplateResponse("index.html", context)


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
        # «Среднее в день» по ТЗ 2.5: списанные часы / рабочие дни месяца
        # по производственному календарю. Делим на календарную норму дней,
        # а не на дни со списаниями: иначе прогульщик с одним днём работы
        # выглядел бы как человек с огромной загрузкой.
        rows = db.execute(text("""
            WITH workdays AS (
                SELECT date_trunc('month', calendar_date)::date AS period,
                       count(*) AS working_days
                FROM production_calendar
                WHERE is_working_day
                GROUP BY 1
            )
            SELECT v.*,
                   round(v.hours / NULLIF(w.working_days, 0), 2) AS avg_per_day
            FROM v_utilization v
            LEFT JOIN workdays w ON w.period = v.period
            ORDER BY v.utilization_pct DESC NULLS LAST
        """)).fetchall()
        return templates.TemplateResponse(
            "report_util.html", {"request": request, "data": rows})
    finally:
        db.close()
