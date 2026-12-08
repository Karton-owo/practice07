"""
Веб-слой: форма загрузки Excel + отчётные страницы.

ВАЖНО (архитектура): это НЕ отдельное приложение. Здесь только APIRouter,
а единственный экземпляр FastAPI живёт в app/main.py - иначе получается
два приложения и вечный выбор "какой uvicorn запускать" (грабли с
command: в compose, помнишь?).

    /            - форма загрузки файла (POST -> импорт)
    /report/cost - таблица "Траты по проектам" (часы; деньги - после ставок)
    /report/util - утилизация (появится на днях 8-10)
    /allocation  - настройка общих проектов, целей и весов (ТЗ 2.4)

JSON-API (сотрудники и т.д.) остаётся в app.main - для программ; страницы - для Марии.
"""
import json
import os
import shutil
import tempfile
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy import text

from app import cloud_export
from app import models
from app import seed as employee_seed
from app.allocation_api import replace_rules
from app.database import SessionLocal
from app.importer import (
    COLUMN_MAP,
    load_excel,
    parse_report_period,
    promote_to_fact,
    run_import,
)
from app.reset_data import reset_business_data
from app.schemas import AllocationRuleIn, AllocationRulesSet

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


def _allocation_context(
    general_id: int | None = None,
    error: str | None = None,
) -> dict:
    """Данные для страницы настройки аллокации (тонкий слой над SQL)."""
    db = SessionLocal()
    try:
        projects = db.execute(text("""
            SELECT p.id, p.name,
                   COALESCE(p.is_general, false) AS is_general,
                   COALESCE(s.status, 'not_general') AS status,
                   COALESCE(s.rule_count, 0) AS rule_count,
                   COALESCE(s.weight_sum, 0) AS weight_sum
            FROM projects p
            LEFT JOIN v_allocation_status s ON s.project_id = p.id
            ORDER BY p.name
        """)).fetchall()

        generals = [p for p in projects if p.is_general]
        selected = None
        rules = []
        if general_id is not None:
            selected = next((p for p in projects if p.id == general_id), None)
            if selected is not None and selected.is_general:
                rules = db.execute(text("""
                    SELECT r.id, r.target_project_id, r.weight_coefficient,
                           tp.name AS target_name
                    FROM allocation_rules r
                    JOIN projects tp ON tp.id = r.target_project_id
                    WHERE r.general_project_id = :gid
                    ORDER BY tp.name
                """), {"gid": general_id}).fetchall()

        return {
            "projects": projects,
            "generals": generals,
            "selected": selected,
            "rules": rules,
            "error": error,
        }
    finally:
        db.close()


@router.get("/allocation")
def allocation_page(request: Request, general_id: int | None = None):
    context = _allocation_context(general_id)
    context["request"] = request
    return templates.TemplateResponse("allocation.html", context)


@router.post("/allocation/general")
def allocation_mark_general(project_id: int = Form(...)):
    db = SessionLocal()
    try:
        project = db.get(models.Project, project_id)
        if project is None:
            return RedirectResponse("/allocation", status_code=303)

        project.is_general = True
        db.commit()
        return RedirectResponse(
            f"/allocation?general_id={project_id}", status_code=303
        )
    finally:
        db.close()


@router.post("/allocation/{general_id}/unset")
def allocation_unset_general(general_id: int):
    db = SessionLocal()
    try:
        project = db.get(models.Project, general_id)
        if project is not None:
            # Сначала правила, потом флаг: триггер суммы весов допускает
            # пустой набор (0 правил), поэтому удаление всего набора безопасно.
            db.query(models.AllocationRule).filter(
                models.AllocationRule.general_project_id == general_id
            ).delete(synchronize_session=False)
            project.is_general = False
            db.commit()
        return RedirectResponse("/allocation", status_code=303)
    finally:
        db.close()


@router.post("/allocation/{general_id}/rules")
async def allocation_save_rules(general_id: int, request: Request):
    form = await request.form()
    target_ids = [
        str(value).strip()
        for value in form.getlist("target_id")
        if str(value).strip()
    ]
    weights_raw = [
        str(value).strip().replace(",", ".")
        for value in form.getlist("weight")
        if str(value).strip()
    ]

    error = None
    if not target_ids:
        error = "Добавьте хотя бы один целевой проект."
    elif len(target_ids) != len(weights_raw):
        error = "Количество целей и весов не совпадает."
    else:
        try:
            rules = [
                AllocationRuleIn(
                    target_project_id=int(target_id),
                    weight_coefficient=Decimal(weight_raw),
                )
                for target_id, weight_raw in zip(target_ids, weights_raw)
            ]
            # Триггер БД тоже проверит сумму, но пользователю нужна
            # понятная ошибка до похода в базу.
            total = sum(
                (rule.weight_coefficient for rule in rules), Decimal("0")
            )
            if total != Decimal("1"):
                raise ValueError(f"Сумма весов = {total}, нужна ровно 1.")

            db = SessionLocal()
            try:
                replace_rules(
                    AllocationRulesSet(
                        general_project_id=general_id,
                        rules=rules,
                    ),
                    db=db,
                )
            finally:
                db.close()
            return RedirectResponse(
                f"/allocation?general_id={general_id}", status_code=303
            )
        except HTTPException as exc:
            error = str(exc.detail)
        except ValidationError as exc:
            error = "Проверьте цели и веса: " + "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in exc.errors()
            )
        except (InvalidOperation, ValueError) as exc:
            error = str(exc)

    context = _allocation_context(general_id, error)
    context["request"] = request
    return templates.TemplateResponse("allocation.html", context)


def _as_float(value) -> float:
    """Decimal/None из БД -> float для JSON боковой панели."""
    return float(value) if value is not None else 0.0


@router.get("/report/cost")
def report_cost(request: Request):
    db = SessionLocal()
    try:
        # Таблица остаётся плоской и сортируется по итоговым часам.
        # v_project_cost_report добавляет строку общего проекта-пула; связями
        # для боковой панели занимается v_allocation_details.
        rows = db.execute(text("""
            SELECT * FROM v_project_cost_report
            ORDER BY total_hours DESC, project_name
        """)).fetchall()

        detail_rows = db.execute(text("""
            SELECT * FROM v_allocation_details
            ORDER BY general_project_name, target_project_name
        """)).fetchall()

        generals: dict[int, dict] = {}
        targets: dict[int, dict] = {}
        for d in detail_rows:
            general = generals.setdefault(d.general_project_id, {
                "id": d.general_project_id,
                "name": d.general_project_name,
                "target_count": int(d.target_count or 0),
                "group_hours": _as_float(d.group_hours),
                "group_cost": _as_float(d.group_cost),
                "group_hours_without_rate": _as_float(d.group_hours_without_rate),
                "targets": [],
            })
            general["targets"].append({
                "id": d.target_project_id,
                "name": d.target_project_name,
                "weight": _as_float(d.weight_coefficient),
                "hours": _as_float(d.pair_hours),
                "cost": _as_float(d.pair_cost),
                "hours_without_rate": _as_float(d.pair_hours_without_rate),
                "own_hours": _as_float(d.target_own_hours),
                "total_hours": _as_float(d.target_total_hours),
                "total_cost": _as_float(d.target_total_cost),
            })

            target = targets.setdefault(d.target_project_id, {
                "id": d.target_project_id,
                "name": d.target_project_name,
                "own_hours": _as_float(d.target_own_hours),
                "own_cost": _as_float(d.target_own_cost),
                "hours_from_general": _as_float(d.target_hours_from_general),
                "total_hours": _as_float(d.target_total_hours),
                "total_cost": _as_float(d.target_total_cost),
                "hours_without_rate": _as_float(d.target_hours_without_rate),
                "sources": [],
            })
            target["sources"].append({
                "id": d.general_project_id,
                "name": d.general_project_name,
                "weight": _as_float(d.weight_coefficient),
                "hours": _as_float(d.pair_hours),
                "cost": _as_float(d.pair_cost),
            })

        for general in generals.values():
            general["targets"].sort(key=lambda item: (-item["weight"], item["name"]))
        for target in targets.values():
            target["sources"].sort(key=lambda item: (-item["weight"], item["name"]))

        allocation = {"generals": generals, "targets": targets}
        allocation_json = json.dumps(allocation, ensure_ascii=False)

        return templates.TemplateResponse(
            "report.html",
            {
                "request": request,
                "data": rows,
                "allocation": allocation,
                "allocation_json": allocation_json,
            },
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
