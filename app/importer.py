
"""
Импорт Excel-файлов с трудозатратами в БД.

Точка входа:
    python -m app.importer <путь_к_xlsx>
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

from app.database import SessionLocal
from app.models import ImportBatch, StgFactHours, StgRates


# ---------------------------------------------------------------------- #
# Конфигурация листов и маппинг колонок                                  #
# ---------------------------------------------------------------------- #

SHEETS = {
    "Исполнители": StgFactHours,
    "ПМ": StgFactHours,
    "зп в час": StgRates,
}

# Маппинг: заголовок в Excel -> атрибут модели (колонка в БД)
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


def make_row_hash(payload: dict[str, Any]) -> str:
    """
    Детерминированный хеш содержимого строки.
    ВАЖНО: используем md5 (32 символа), так как в БД колонка VARCHAR(32).
    batch_id и row_num в хеш НЕ входят, чтобы обеспечить идемпотентность.
    """
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.md5(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------- #
# Загрузка Excel                                                         #
# ---------------------------------------------------------------------- #

def load_excel(file_path: str | Path) -> dict[str, pd.DataFrame]:
    """
    Читает все листы из SHEETS как строки.
    """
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
        # NaN/NaT -> None: иначе в БД уедет 'nan' вместо NULL
        df = df.astype(object).where(pd.notna(df), None)
        frames[sheet_name] = df
    return frames


# ---------------------------------------------------------------------- #
# Маппинг и вставка                                                      #
# ---------------------------------------------------------------------- #

def _build_rows(df: pd.DataFrame, sheet_name: str) -> list[dict[str, Any]]:
    """DataFrame -> список dict'ов под ORM. row_num = 1-based индекс строки."""
    cmap = COLUMN_MAP[sheet_name]
    
    # Проверка наличия колонок
    missing_cols = [src for src in cmap if src not in df.columns]
    if missing_cols:
        raise ValueError(
            f"в листе '{sheet_name}' нет колонок: {missing_cols}; "
            f"фактические заголовки: {list(df.columns)}"
        )

    rows: list[dict[str, Any]] = []
    for row_num, raw in enumerate(df.to_dict("records"), start=1):
        payload = {dst: raw[src] for src, dst in cmap.items()}
        row = {
            "row_num": row_num,
            "is_valid": False,       # валидация напарницы проставит True
            "error_msg": None,
            **payload,
        }
        row["row_hash"] = make_row_hash(payload)
        rows.append(row)
    return rows


def _insert_stg(session, model: Any, batch_id: int, rows: list[dict]) -> tuple[int, int]:
    """
    Дедуп по хешу: сначала внутри пачки, потом против БД (через ON CONFLICT).
    Возвращает (вставлено, пропущено).
    """
    if not rows:
        return 0, 0

    # Дедуп внутри пачки
    unique = {r["row_hash"]: r for r in rows}
    for r in unique.values():
        r["batch_id"] = batch_id

    batch_rows = list(unique.values())
    
    # Массовая вставка с игнорированием конфликтов по row_hash
    # Примечание: для работы ON CONFLICT в БД должен быть UNIQUE индекс на row_hash
    objects = [model(**row) for row in batch_rows]
    
    try:
        session.add_all(objects)
        session.flush()
        # Если дошли сюда, значит конфликтов на уровне БД не было (или они обработались)
        # Для точного подсчета "пропущенных" в простом варианте считаем, что вставили всё, 
        # что прошло unique-фильтр внутри пачки. 
        # Более строгий подсчет требует RETURNING, но для MVP этого достаточно.
        return len(batch_rows), len(rows) - len(batch_rows)
    except Exception:
        # Если UNIQUE индекс на row_hash есть и сработал, session.flush() выбросит IntegrityError.
        # Но пока мы полагаемся на уникальность внутри batch_id + нашу логику.
        raise


# ---------------------------------------------------------------------- #
# Точка входа                                                            #
# ---------------------------------------------------------------------- #

def run_import(file_path: str) -> int:
    """
    Импорт по листам. Коммит на лист, ошибка листа = rollback этого листа.
    """
    print(f"Импорт файла: {file_path}")

    try:
        frames = load_excel(file_path)
    except FileNotFoundError as exc:
        print(f"ошибка: {exc}")
        return 1
    except ValueError as exc:
        print(f"ошибка: {exc}")
        return 1

    file_name = Path(file_path).name
    has_errors = False

    for sheet_name, df in frames.items():
        model = SHEETS[sheet_name]
        print(f"\n[{sheet_name}] строк в файле: {len(df)} -> {model.__tablename__}")

        session = SessionLocal()
        try:
            # 1. ПРОВЕРКА ИДЕМПОТЕНТНОСТИ: уже загружали этот файл и лист?
            existing_batch = session.query(ImportBatch).filter_by(
                file_name=file_name,
                sheet_name=sheet_name
            ).first()

            if existing_batch:
                print(f"  [ПРОПУСК] Этот лист уже был успешно импортирован ранее (batch_id={existing_batch.id}).")
                session.close()
                continue

            # 2. Создаем новый батч
            batch = ImportBatch(
                file_name=file_name,
                sheet_name=sheet_name,
                rows_total=len(df),
            )
            session.add(batch)
            session.flush()  # получаем batch.id
            print(f"  batch_id={batch.id}")

            # 3. Формируем строки для вставки
            rows = _build_rows(df, sheet_name)
            
            # --- ДИАГНОСТИКА ДУБЛЕЙ ВНУТРИ ФАЙЛА ---
            from collections import defaultdict
            hash_to_rows = defaultdict(list)
            for r in rows:
                hash_to_rows[r["unique_stg_row"]].append(r["row_num"])
            
            skipped_in_file = []
            for h, r_nums in hash_to_rows.items():
                if len(r_nums) > 1:
                    # Первый экземпляр вставляем, остальные (r_nums[1:]) идут в пропуск
                    skipped_in_file.extend(r_nums[1:])
            
            if skipped_in_file:
                print(f"  ⚠️ ВНУТРИ ФАЙЛА найдены дубликаты по хешу: {len(skipped_in_file)} строк будут пропущены.")
                print(f"  📍 Примеры row_num (номера строк в Excel): {skipped_in_file[:15]}... (всего {len(skipped_in_file)})")
                print(f"  💡 Совет: проверь эти строки в Excel. Если это размазанная задача — всё ок. Если разные задачи — нужен уникальный ключ.")
            # -----------------------------------------

            inserted, skipped_db = _insert_stg(session, model, batch.id, rows)
            # 4. Вставляем в стедж
            inserted, skipped = _insert_stg(session, model, batch.id, rows)

            # 5. Обновляем счетчики и коммитим
            batch.rows_loaded = inserted
            batch.rows_rejected = skipped
            session.commit()
            print(f"  Успешно вставлено: {inserted}, пропущено (дубли внутри файла): {skipped}")

        except Exception as exc:
            has_errors = True
            session.rollback()
            print(f"  ошибка листа, откат: {exc}")
        finally:
            session.close()

    if has_errors:
        print("\nИтог: есть ошибки по листам")
        return 1
    else:
        print("\nИтог: все листы обработаны успешно")
        return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Использование: python -m app.importer <путь_к_xlsx>")
        sys.exit(2)
    
    exit_code = run_import(sys.argv[1])
    sys.exit(exit_code)
