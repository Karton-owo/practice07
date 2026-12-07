"""
Импорт Excel-файлов с трудозатратами и ставками в БД, валидация и перенос в витрину фактов.

Точки входа:
    python -m app.importer import <путь_к_xlsx>
    python -m app.importer promote --batch <batch_id> [--period YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import zipfile
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from app.database import SessionLocal
from app.models import ImportBatch, StgFactHours, StgRates
from app.rates import RateInput, open_prev_and_insert
from app.validate import validate_batch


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
    canonical_items = sorted(payload.items()) + [("__occurrence__", occurrence)]
    return hashlib.md5(str(canonical_items).encode("utf-8")).hexdigest()


def parse_report_period(
    period_str: str | date | datetime | None,
    file_name: str | None = None,
) -> date | None:
    # UI мог передать уже разобранный date (например, подсказку из имени
    # файла) — это не ошибка, просто нормализуем к первому числу месяца.
    if isinstance(period_str, datetime):
        return period_str.date().replace(day=1)
    if isinstance(period_str, date):
        return period_str.replace(day=1)

    if period_str:
        clean = period_str.strip()
        if re.fullmatch(r"\d{4}-\d{2}", clean):
            clean += "-01"
        return date.fromisoformat(clean).replace(day=1)

    match = re.search(r"(?<!\d)(0[1-9]|1[0-2])-(20\d{2})(?!\d)", file_name or "")
    if match:
        return date(int(match.group(2)), int(match.group(1)), 1)
    return None


# Русский Excel сохраняет CSV в cp1251, а «Сохранить как CSV UTF-8» — в utf-8-sig.
# Пробуем по порядку, а не угадываем расширением.
_CSV_ENCODINGS = ("utf-8-sig", "cp1251")
SOURCE_SUFFIXES = {".xlsx", ".xlsm", ".csv", ".zip"}


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    return df.astype(object).where(pd.notna(df), None)


def _read_csv(data) -> pd.DataFrame:
    """CSV без угадывания разделителя вручную: sep=None + python-engine сам найдёт , или ;."""
    last_error: Exception | None = None
    for encoding in _CSV_ENCODINGS:
        try:
            if isinstance(data, (bytes, bytearray)):
                df = pd.read_csv(
                    io.BytesIO(data), dtype=str, sep=None, engine="python",
                    encoding=encoding,
                )
            else:
                df = pd.read_csv(
                    data, dtype=str, sep=None, engine="python", encoding=encoding,
                )
            return _normalize(df)
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(f"не удалось прочитать CSV ни в utf-8, ни в cp1251: {last_error}")


def _detect_csv_sheet(df: pd.DataFrame) -> str:
    """
    Один CSV = один лист (в CSV нет страниц). Лист определяем по заголовкам:

    - есть колонки ставок -> «зп в час»;
    - есть колонки фактов и хотя бы одна дата -> «Исполнители»;
    - есть колонки фактов, дат нет -> «ПМ» (сводка «отработал норму», без дат).
    """
    if all(col in df.columns for col in COLUMN_MAP["зп в час"]):
        return "зп в час"

    fact_cols = COLUMN_MAP["Исполнители"]
    if all(col in df.columns for col in fact_cols):
        date_col = "дата списания времени"
        has_dates = any(
            str(value).strip() not in ("", "None", "nan")
            for value in df[date_col].tolist()
        )
        return "Исполнители" if has_dates else "ПМ"

    raise ValueError(
        "в CSV нет колонок ни листа «Исполнители»/«ПМ», ни листа «зп в час»; "
        f"фактические заголовки: {list(df.columns)}"
    )


def _load_zip(path: Path) -> dict[str, pd.DataFrame]:
    """
    ZIP с CSV внутри: имена файлов не важны (кириллица в архивах Windows
    часто ломается), лист определяется по колонкам. Дубли листов - ошибка:
    непонятно, какой файл главнее.
    """
    frames: dict[str, pd.DataFrame] = {}
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.lower().endswith(".csv"):
                continue
            df = _read_csv(archive.read(info))
            try:
                sheet_name = _detect_csv_sheet(df)
            except ValueError as exc:
                raise ValueError(f"{info.filename}: {exc}") from exc
            if sheet_name in frames:
                raise ValueError(
                    f"в архиве два CSV одного листа «{sheet_name}»: "
                    f"{info.filename} - оставьте по одному файлу на лист"
                )
            frames[sheet_name] = df

    if not frames:
        raise ValueError("в ZIP нет ни одного .csv")
    return frames


def load_source(file_path: str | Path) -> dict[str, pd.DataFrame]:
    """
    Читает выгрузку в {имя листа: DataFrame}.

    - .xlsx/.xlsm - книга с тремя листами (как раньше, все три обязательны);
    - .csv - один лист, тип определяется по заголовкам;
    - .zip - архив с CSV (по одному на лист), удобно разом загрузить три.
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"файл не найден: {path}")

    suffix = path.suffix.lower()
    if suffix == ".csv":
        df = _read_csv(path)
        return {_detect_csv_sheet(df): df}
    if suffix == ".zip":
        return _load_zip(path)
    if suffix not in {".xlsx", ".xlsm"}:
        raise ValueError(
            f"неподдерживаемый формат {suffix or '(без расширения)'}: "
            "ожидается .xlsx, .csv или .zip с CSV"
        )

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
        frames[sheet_name] = _normalize(df)
    return frames


# Обратная совместимость: старое имя использовалось в make_fixture.py и доках.
load_excel = load_source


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

        rows.append({
            "row_num": row_num,
            "row_hash": make_row_hash(payload, occurrence=occurrence),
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
    objects = [model(**row) for row in unique.values()]
    session.add_all(objects)
    session.flush()
    inserted_count = sum(1 for obj in objects if obj.id is not None)
    return inserted_count, len(rows) - inserted_count
def _promote_rates(session, batch_id: int, report_period: date | None) -> tuple[int, int]:
    """
    Переносит валидные ставки из stg_rates в rates по схеме SCD-2 через общий модуль app.rates.

    Ставки за период X импортируются, если ни у одного человека нет открытой ставки,
    начинающейся позже X; иначе — отказ со списком.
    """
    if report_period is None:
        raise ValueError(
            f"Для переноса ставок (batch_id={batch_id}) требуется отчётный период (valid_from). "
            f"Укажите --period YYYY-MM-DD или добавьте ММ-ГГГГ в имя файла."
        )

    unvalidated = session.execute(
        text("SELECT count(*) FROM stg_rates WHERE batch_id = :batch_id AND is_valid = false AND error_msg IS NULL"),
        {"batch_id": batch_id},
    ).scalar() or 0
    if unvalidated > 0:
        raise ValueError(f"Батч ставок id={batch_id} не валидирован (непроверенных строк: {unvalidated}).")

    rows = session.execute(
        text("""
            SELECT
                e.id AS emp_id,
                replace(s.raw_salary, ',', '.')::numeric AS salary_num,
                replace(s.raw_hourly_cost, ',', '.')::numeric AS cost_num
            FROM stg_rates s
            JOIN employees e ON e.jira_login = lower(trim(s.raw_assignee))
            WHERE s.batch_id = :batch_id AND s.is_valid = true
        """),
        {"batch_id": batch_id},
    ).all()

    items = [
        RateInput(
            employee_id=r.emp_id,
            monthly_salary=Decimal(str(r.salary_num)),
            hourly_cost=Decimal(str(r.cost_num)) if r.cost_num is not None else None,
        )
        for r in rows
    ]

    loaded, closed, skipped = open_prev_and_insert(session, items, valid_from=report_period)
    session.commit()
    print(
        f"[PROMOTE RATES batch_id={batch_id} | valid_from={report_period}] "
        f"loaded={loaded}, closed_prev={closed}, skipped={skipped} (valid={len(items)})"
    )
    return loaded, skipped


def promote_to_fact(session, batch_id: int, period_str: str | None = None) -> tuple[int, int]:
    """
    Переносит валидные строки батча в целевую таблицу (fact_hours или rates).
    Блокирует запуск, если батч не прошёл валидацию.
    """
    batch = session.get(ImportBatch, batch_id)
    if not batch:
        raise ValueError(f"Батч с id={batch_id} не найден в import_batch")

    report_period = parse_report_period(period_str, batch.file_name)

    if batch.sheet_name == "зп в час":
        return _promote_rates(session, batch_id, report_period)

    unvalidated = session.execute(
        text("SELECT count(*) FROM stg_fact_hours WHERE batch_id = :batch_id AND is_valid = false AND error_msg IS NULL"),
        {"batch_id": batch_id},
    ).scalar() or 0
    if unvalidated > 0:
        raise ValueError(
            f"Батч id={batch_id} ('{batch.sheet_name}') не валидирован (непроверенных строк: {unvalidated}). "
            f"Сначала запустите валидацию."
        )

    has_missing_dates = session.execute(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM stg_fact_hours
                WHERE batch_id = :batch_id AND is_valid = true
                  AND (raw_work_date IS NULL OR trim(raw_work_date) = '')
            )
        """),
        {"batch_id": batch_id},
    ).scalar()

    if has_missing_dates and report_period is None:
        raise ValueError(
            f"В батче id={batch_id} есть строки без даты (сводка ПМ), а период не определён. "
            f"Укажите --period YYYY-MM-DD или добавьте ММ-ГГГГ в имя файла."
        )

    sql = text("""
        WITH src AS (
            SELECT s.*, e.id AS emp_id, trim(s.raw_project) AS clean_project,
                   NULLIF(trim(s.raw_work_date), '') AS clean_date
            FROM stg_fact_hours s
            JOIN employees e ON e.jira_login = lower(trim(s.raw_assignee))
            WHERE s.batch_id = :batch_id AND s.is_valid = true
        ),
        prj AS (
            INSERT INTO projects (name)
            SELECT DISTINCT clean_project FROM src
            WHERE clean_project IS NOT NULL AND clean_project <> ''
            ON CONFLICT (name) DO NOTHING
            RETURNING id, name
        ),
        prj_all AS (
            SELECT id, name FROM projects UNION SELECT id, name FROM prj
        ),
        ins AS (
            INSERT INTO fact_hours (
                employee_id, project_id, work_date, period,
                hours_spent, description, jira_issue_key, jira_worklog_id
            )
            SELECT
                src.emp_id, prj_all.id,
                CASE WHEN src.clean_date IS NOT NULL THEN src.clean_date::date ELSE NULL END,
                CASE WHEN src.clean_date IS NULL THEN date_trunc('month', CAST(:report_period AS date))::date ELSE NULL END,
                replace(src.raw_hours, ',', '.')::numeric,
                NULL, coalesce(src.raw_issue_key, ''), src.row_hash
            FROM src
            JOIN prj_all ON prj_all.name = src.clean_project
            ON CONFLICT (jira_worklog_id) DO NOTHING
            RETURNING id
        )
        SELECT (SELECT count(*) FROM src) AS total_valid, (SELECT count(*) FROM ins) AS loaded_count;
    """)

    result = session.execute(sql, {"batch_id": batch_id, "report_period": report_period}).one()
    total_valid = result.total_valid or 0
    loaded = result.loaded_count or 0
    skipped = total_valid - loaded
    session.commit()
    print(f"[PROMOTE batch_id={batch_id} | period={report_period}] loaded={loaded}, skipped={skipped} (valid={total_valid})")
    return loaded, skipped


def run_import(file_path: str, period_str: str | None = None) -> list:
    """Импорт файла в staging + валидация.

    Возвращает список (batch_id, лист, сколько строк вставилось в staging);
    при фатальной ошибке файла - []. promote_to_fact НЕ вызывает: это шаг
    пользователя (`python -m app.importer promote --batch N --period ...`),
    период часто известен только человеку.
    """
    print(f"Начинаю импорт файла: {file_path}")
    try:
        frames = load_source(file_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ошибка: {exc}")
        return []

    file_name = Path(file_path).name
    has_errors = False
    # (batch_id, лист, сколько строк в staging реально вставилось) — для UI и promote
    processed: list[tuple[int, str, int]] = []

    # Файл загружают во временный путь с уникальным именем, поэтому имя файла
    # для журнала берём из формы: import_batch.file_name = подсказка периода
    # ("2026-11"), а promote_to_fact разбирает период из batch.file_name сам.
    # date/datetime приводим к строке: file_name — VARCHAR, а не дата.
    if isinstance(period_str, datetime):
        period_hint = period_str.date().isoformat()
    elif isinstance(period_str, date):
        period_hint = period_str.isoformat()
    else:
        period_hint = period_str or file_name

    for sheet_name, df in frames.items():
        print(f"\nОбработка листа: {sheet_name}\n  Строк в файле: {len(df)}")
        session = SessionLocal()
        try:
            batch = ImportBatch(file_name=period_hint, sheet_name=sheet_name, rows_total=len(df))
            session.add(batch)
            session.flush()
            print(f"  Создан batch_id: {batch.id}")

            rows = _build_rows(df, sheet_name)
            model = StgFactHours if sheet_name != "зп в час" else StgRates
            inserted, skipped = _insert_stg(session, model, batch.id, rows)
            batch.rows_loaded = inserted
            batch.rows_rejected = skipped
            session.flush()

            # Сразу запускаем валидацию напарницы (validate_batch делает commit)
            val_sheet = "rates" if sheet_name == "зп в час" else sheet_name
            v_ok, v_bad, counters = validate_batch(session, batch.id, val_sheet)
            print(
                f"  Staging: {inserted} (пропущено: {skipped}) | "
                f"Валидация: valid={v_ok}, invalid={v_bad} {counters if counters else ''}"
            )
            processed.append((batch.id, val_sheet, inserted))
        except Exception as exc:
            has_errors = True
            session.rollback()
            print(f"  ОШИБКА на листе '{sheet_name}': {exc}")
        finally:
            session.close()

    print(f"\n{'='*50}\nИтог: обработано листов: {len(processed)}")
    if has_errors:
        print("Статус: ЗАВЕРШЕНО С ОШИБКАМИ")
    else:
        print("Статус: УСПЕШНО")
    return processed


def main(argv: list[str] | None = None) -> int:
    prog = argparse.ArgumentParser(prog="python -m app.importer")
    sub = prog.add_subparsers(dest="cmd", required=True)

    p_import = sub.add_parser("import", help="Импорт Excel-файла в staging с валидацией")
    p_import.add_argument("path", help="Путь к .xlsx файлу")

    p_promote = sub.add_parser("promote", help="Перенос валидных строк батча в fact_hours или rates")
    p_promote.add_argument("--batch", type=int, required=True, help="ID батча")
    p_promote.add_argument("--period", type=str, default=None, help="Отчётный месяц (YYYY-MM-DD или YYYY-MM)")

    args = prog.parse_args(argv)
    if args.cmd == "import":
        # run_import возвращает список обработанных листов; код возврата CLI -
        # 0, если хоть один лист прошёл (детали видит оператор по логам)
        processed = run_import(args.path)
        return 0 if processed else 1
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


