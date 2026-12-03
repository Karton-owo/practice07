"""
Импорт Excel-файлов с трудозатратами в БД и перенос в витрину фактов.

Точки входа:
    python -m app.importer import <путь_к_xlsx>
    python -m app.importer promote --batch <batch_id> [--period YYYY-MM-DD]

Правило определения отчётного периода для сводных строк без даты (лист «ПМ»):
    1. Если передан флаг --period YYYY-MM-DD (или YYYY-MM), используется первое число месяца.
    2. Иначе скрипт ищет шаблон ММ-ГГГГ (например, '11-2026') в имени файла батча (import_batch.file_name).
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from app.database import SessionLocal
from app.models import ImportBatch, StgFactHours, StgRates


SHEETS = {
    "Исполнители": StgFactHours,
    "ПМ": StgFactHours,
    "зп в час": StgRates,
}

_FACT_MAP = {
    "дата списания времени": "raw_work_date",
    "исполнитель": "raw_assignee",
    "роль": "raw_role",
    "название проекта": "raw_project",
    "классификация проекта": "raw_project_class",
    "ключ задачи": "raw_issue_key",
    "затрачено (ч)": "raw_hours",
}

COLUMN_MAP = {
    "Исполнители": _FACT_MAP,
    "ПМ": _FACT_MAP,
    "зп в час": {
        "assignee": "raw_assignee",
        "role": "raw_role",
        "зп": "raw_salary",
        "стоимость 1 часа": "raw_hourly_cost",
    },
}


def make_row_hash(payload: dict[str, Any], occurrence: int = 1) -> str:
    """
    Детерминированный хеш содержимого строки с учётом порядкового номера
    вхождения одинаковых строк в файле (occurrence: 1, 2, 3...).
    Сохраняет легитимные повторные списания и гарантирует идемпотентность.
    """
    canonical_items = sorted(payload.items()) + [("__occurrence__", occurrence)]
    canonical = str(canonical_items)
    return hashlib.md5(canonical.encode("utf-8")).hexdigest()


def parse_report_period(period_str: str | None, file_name: str) -> date | None:
    """
    Определяет дату начала отчётного месяца:
    1) из явного аргумента --period (YYYY-MM-DD или YYYY-MM),
    2) из имени файла по шаблону ММ-ГГГГ (например, '11-2026' -> 2026-11-01).
    """
    if period_str:
        clean = period_str.strip()
        if re.fullmatch(r"\d{4}-\d{2}", clean):
            clean += "-01"
        parsed = date.fromisoformat(clean)
        return parsed.replace(day=1)

    match = re.search(r"(?<!\d)(0[1-9]|1[0-2])-(20\d{2})(?!\d)", file_name)
    if match:
        month, year = int(match.group(1)), int(match.group(2))
        return date(year, month, 1)

    return None


def load_excel(file_path: str | Path) -> dict[str, pd.DataFrame]:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"файл не найден: {path}")

    try:
        xl = pd.ExcelFile(path)
    except Exception as exc:
        raise ValueError(f"не удалось открыть Excel-файл {path.name}: {exc}") from exc

    missing = set(SHEETS) - set(xl.sheet_names)
    if missing:
        raise ValueError("в файле нет листов: " + ", ".join(sorted(missing)))

    frames: dict[str, pd.DataFrame] = {}
    for sheet_name in SHEETS:
        df = pd.read_excel(xl, sheet_name=sheet_name, dtype=str)
        df = df.astype(object).where(pd.notna(df), None)
        frames[sheet_name] = df
    return frames


def _build_rows(df: pd.DataFrame, sheet_name: str) -> list[dict[str, Any]]:
    cmap = COLUMN_MAP[sheet_name]

    missing_cols = [src for src in cmap if src not in df.columns]
    if missing_cols:
        raise ValueError(
            f"в листе '{sheet_name}' нет колонок: {missing_cols}; "
            f"фактические заголовки: {list(df.columns)}"
        )

    rows: list[dict[str, Any]] = []
    content_counts: defaultdict[str, int] = defaultdict(int)
    repeated_entries = 0

    for row_num, raw in enumerate(df.to_dict("records"), start=1):
        payload = {dst: raw[src] for src, dst in cmap.items()}
        base_key = str(sorted(payload.items()))
        content_counts[base_key] += 1
        occurrence = content_counts[base_key]

        if occurrence > 1:
            repeated_entries += 1

        row_hash = make_row_hash(payload, occurrence=occurrence)
        rows.append({
            "row_num": row_num,
            "row_hash": row_hash,
            "is_valid": False,
            "error_msg": None,
            **payload,
        })

    if repeated_entries:
        print(
            f"  ℹ️ Найдено повторных списаний с одинаковыми полями: {repeated_entries} "
            f"(сохранены с нумерацией вхождения в row_hash)."
        )

    return rows


def _insert_stg(session, model: Any, batch_id: int, rows: list[dict]) -> tuple[int, int]:
    if not rows:
        return 0, 0

    unique = {r["row_hash"]: r for r in rows}
    for r in unique.values():
        r["batch_id"] = batch_id

    batch_rows = list(unique.values())
    objects = [model(**row) for row in batch_rows]

    session.add_all(objects)
    session.flush()

    inserted_count = sum(1 for obj in objects if obj.id is not None)
    skipped_count = len(rows) - inserted_count

    return inserted_count, skipped_count

def promote_to_fact(session, batch_id: int, period_str: str | None = None) -> tuple[int, int]:
    """
    Переносит валидные строки батча из stg_fact_hours в fact_hours.
    - Если в строке заполнена raw_work_date -> пишет work_date, period=NULL.
    - Если raw_work_date пустая (сводка ПМ) -> пишет work_date=NULL, period=date_trunc('month', :report_period).
    Возвращает кортеж (loaded, skipped).
    """
    batch = session.get(ImportBatch, batch_id)
    if not batch:
        raise ValueError(f"Батч с id={batch_id} не найден в import_batch")

    report_period = parse_report_period(period_str, batch.file_name)

    # Проверяем, есть ли в валидных строках батча записи без даты
    has_missing_dates = session.execute(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM stg_fact_hours
                WHERE batch_id = :batch_id
                  AND is_valid = true
                  AND (raw_work_date IS NULL OR trim(raw_work_date) = '')
            )
        """),
        {"batch_id": batch_id},
    ).scalar()

    if has_missing_dates and report_period is None:
        raise ValueError(
            f"В батче id={batch_id} есть строки без даты (сводка ПМ), а отчётный период не определён. "
            f"Укажите --period YYYY-MM-DD или добавьте ММ-ГГГГ в имя файла."
        )

    sql = text("""
        WITH src AS (
            SELECT 
                s.*, 
                e.id AS emp_id,
                trim(s.raw_project) AS clean_project,
                NULLIF(trim(s.raw_work_date), '') AS clean_date
            FROM stg_fact_hours s
            JOIN employees e ON e.jira_login = lower(trim(s.raw_assignee))
            WHERE s.batch_id = :batch_id AND s.is_valid = true
        ),
        prj AS (
            INSERT INTO projects (name)
            SELECT DISTINCT clean_project 
            FROM src
            WHERE clean_project IS NOT NULL AND clean_project <> ''
            ON CONFLICT (name) DO NOTHING
            RETURNING id, name
        ),
        prj_all AS (
            SELECT id, name FROM projects
            UNION
            SELECT id, name FROM prj
        ),
        ins AS (
            INSERT INTO fact_hours (
                employee_id, project_id, work_date, period, 
                hours_spent, description, jira_issue_key, jira_worklog_id
            )
            SELECT 
                src.emp_id,
                prj_all.id,
                CASE WHEN src.clean_date IS NOT NULL THEN src.clean_date::date ELSE NULL END,
                CASE WHEN src.clean_date IS NULL THEN date_trunc('month', CAST(:report_period AS date))::date ELSE NULL END,
                replace(src.raw_hours, ',', '.')::numeric,
                NULL,
                coalesce(src.raw_issue_key, ''),
                src.row_hash
            FROM src
            JOIN prj_all ON prj_all.name = src.clean_project
            ON CONFLICT (jira_worklog_id) DO NOTHING
            RETURNING id
        )
        SELECT 
            (SELECT count(*) FROM src) AS total_valid,
            (SELECT count(*) FROM ins) AS loaded_count;
    """)

    result = session.execute(
        sql,
        {"batch_id": batch_id, "report_period": report_period},
    ).one()
    total_valid = result.total_valid or 0
    loaded = result.loaded_count or 0
    skipped = total_valid - loaded

    session.commit()
    print(
        f"[PROMOTE batch_id={batch_id} | period={report_period}] "
        f"loaded={loaded}, skipped={skipped} (valid={total_valid})"
    )
    return loaded, skipped


def run_import(file_path: str) -> int:
    print(f"Начинаю импорт файла: {file_path}")

    try:
        frames = load_excel(file_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ошибка: {exc}")
        return 1

    file_name = Path(file_path).name
    has_errors = False
    processed_sheets = 0
    skipped_sheets = 0

    for sheet_name, df in frames.items():
        print(f"\nОбработка листа: {sheet_name}")
        print(f"  Строк в файле: {len(df)}")

        session = SessionLocal()
        try:
            existing_batch = (
                session.query(ImportBatch)
                .filter_by(file_name=file_name, sheet_name=sheet_name)
                .filter(ImportBatch.rows_loaded.isnot(None))
                .first()
            )

            if existing_batch:
                print(
                    f"  [ПРОПУСК] Файл '{file_name}', лист '{sheet_name}' "
                    f"уже был успешно импортирован ранее (batch_id={existing_batch.id})."
                )
                skipped_sheets += 1
                continue

            batch = ImportBatch(
                file_name=file_name,
                sheet_name=sheet_name,
                rows_total=len(df),
            )
            session.add(batch)
            session.flush()
            print(f"  Создан batch_id: {batch.id}")

            rows = _build_rows(df, sheet_name)
            model = StgFactHours if sheet_name != "зп в час" else StgRates
            inserted, skipped = _insert_stg(session, model, batch.id, rows)

            batch.rows_loaded = inserted
            batch.rows_rejected = skipped

            session.commit()
            print(f"  Успешно вставлено в staging: {inserted}, пропущено: {skipped}")
            processed_sheets += 1

        except Exception as exc:
            has_errors = True
            session.rollback()
            print(f"  ОШИБКА на листе '{sheet_name}': {exc}")
            print("  Транзакция откатана.")
        finally:
            session.close()

    print("\n" + "=" * 50)
    print(f"Итог: обработано листов: {processed_sheets}, пропущено: {skipped_sheets}")
    if has_errors:
        print("Статус: ЗАВЕРШЕНО С ОШИБКАМИ")
        return 1
    print("Статус: УСПЕШНО")
    return 0


def main(argv: list[str] | None = None) -> int:
    prog = argparse.ArgumentParser(prog="python -m app.importer")
    sub = prog.add_subparsers(dest="cmd", required=True)

    p_import = sub.add_parser("import", help="Импорт Excel-файла в staging")
    p_import.add_argument("path", help="Путь к .xlsx файлу")

    p_promote = sub.add_parser("promote", help="Перенос валидных строк батча в fact_hours")
    p_promote.add_argument("--batch", type=int, required=True, help="ID батча")
    p_promote.add_argument(
        "--period",
        type=str,
        default=None,
        help="Отчётный месяц (YYYY-MM-DD или YYYY-MM) для сводных строк без даты. По умолчанию берётся из имени файла (ММ-ГГГГ).",
    )

    args = prog.parse_args(argv)

    if args.cmd == "import":
        return run_import(args.path)

    if args.cmd == "promote":
        session = SessionLocal()
        try:
            promote_to_fact(session, args.batch, period_str=args.period)
            return 0
        except Exception as exc:
            session.rollback()
            print(f"ОШИБКА promote (batch_id={args.batch}): {exc}")
            return 1
        finally:
            session.close()

    return 1


if __name__ == "__main__":
    sys.exit(main())

