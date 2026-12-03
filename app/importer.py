"""
Импорт выгрузки Jira (Excel от Марии) в БД.

Путь данных: Excel -> stg_fact_hours (всё как TEXT + хэш) -> валидация -> fact_hours.

Запуск внутри контейнера (файл предварительно скопировать, напр. docker cp):
    docker compose cp "Файл.xlsx" app:/tmp/input.xlsx
    docker compose exec app python -m app.importer /tmp/input.xlsx

Правила, которые здесь закон (не нарушать):
1. pandas читает ВСЁ как dtype=str - типы приводим явно и ловим ошибки.
2. Каждая отвергнутая строка остаётся в stg_fact_hours с заполненным error_msg.
3. Дубли отсекает БД (UNIQUE/ON CONFLICT), а не циклы в Python.
4. Каждый db.commit()/rollback только через try/except с осмысленным логом.
"""
import hashlib
import sys

import pandas as pd

from app.database import SessionLocal  # проверь, как сессия создаётся у тебя в database.py
from app import models

# Листы, которые умеем импортировать, и их поведение
SHEETS = {
    "Исполнители": "daily",   # есть дата -> fact_hours.work_date
    "ПМ": "monthly",          # дат нет   -> fact_hours.period (первый день месяца отчета)
}

# колонка Excel -> колонка stg_fact_hours. Кривые заголовки правятся здесь, а не в коде.
COLUMN_MAP = {
    "дата списания времени": "raw_work_date",
    "исполнитель": "raw_assignee",
    "роль": "raw_role",
    "название проекта": "raw_project",
    "классификация проекта": "raw_project_class",
    "ключ задачи": "raw_issue_key",
    "затрачено (ч)": "raw_hours",
}

# Колонки, участвующие в хэше (идентичность строки = идемпотентность импорта).
HASH_COLUMNS = ["raw_work_date", "raw_assignee", "raw_project", "raw_issue_key", "raw_hours"]


def make_row_hash(row: dict, report_period: str | None) -> str:
    """md5 от склейки значимых полей. Для листа ПМ даты нет - добавляем период,
    иначе одинаковые сводки за разные месяцы схлопнулись бы в один хэш."""
    parts = [str(row.get(col) or "").strip().lower() for col in HASH_COLUMNS]
    parts.append((report_period or "").strip())
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()


def load_excel(path: str) -> dict:
    """Читает нужные листы файла. Возвращает {sheet_name: DataFrame(dtype=str)}."""
    # TODO(студент):
    #  1. pd.ExcelFile(path), проверить, что ожидаемые листы из SHEETS присутствуют,
    #     иначе понятная ошибка ("В файле нет листа ПМ"), а не KeyError от pandas.
    #  2. Читать каждый лист строго dtype=str.
    #  3. Выбросить полностью пустые строки (df.dropna(how="all")).
    #  4. Обернуть в try/except FileNotFoundError / ValueError - импорт не должен
    #     ронять приложение трейсбеком.
    raise NotImplementedError


def validate_rows(db, batch_id: int) -> None:
    """Помечает stg-строки валидными/невалидными. Это САМЫЙ ВАЖНЫЙ шаг."""
    # TODO(студент): для каждой строки батча проверить и при провале записать error_msg:
    #  - raw_hours: приводится к float (decimal_separator!). Пусто/0/отрицательное -> ошибка.
    #    ВНИМАНИЕ: в Excel может быть запятая "1,5".
    #  - raw_work_date: pd.to_datetime(errors="coerce"); NULL допустим ТОЛЬКО для листа ПМ.
    #  - raw_assignee: есть ли сотрудник в employees (по jira_login)? Если нет - строка
    #    не потеряна, но требует предварительного заведения сотрудника (ошибка импорта).
    #  - raw_project: проект создаём на лету, если его нет (INSERT ... ON CONFLICT DO NOTHING),
    #    это НЕ ошибка. Класс проекта - аналогично через project_class.
    #  - лист ПМ: period обязателен.
    # Совет: проверяй векторно на DataFrame, а ошибки пиши построчно - быстрее и видно суть.
    raise NotImplementedError


def promote_to_fact(db, batch_id: int, report_period: str) -> tuple[int, int]:
    """Перенос валидных stg-строк в fact_hours. Один SQL-запрос, НЕ цикл по строкам."""
    # TODO(студент): один INSERT ... SELECT из stg_fact_hours WHERE is_valid:
    #  - employee_id: JOIN employees по jira_login = raw_assignee
    #  - project_id:  JOIN projects по name = raw_project (проекты уже созданы на шаге валидации)
    #  - jira_worklog_id = row_hash
    #  - daily-лист: work_date::date; monthly-лист: work_date NULL, period = report_period
    #  - ON CONFLICT (jira_worklog_id) DO NOTHING  <- защита от повторного файла
    #  - посчитать (loaded, skipped) и вернуть
    # Верни (loaded, rejected) и ОБЯЗАТЕЛЬНО запиши counts в import_batch.
    raise NotImplementedError


def run_import(path: str, report_period: str) -> None:
    """Точка входа: путь к xlsx + период отчета '2026-11' (нужен для листа ПМ)."""
    # TODO(студент): склей шаги: load_excel -> на каждый лист: создать import_batch,
    # вставить сырые строки (batch_id, row_num, COLUMN_MAP, make_row_hash) ->
    # validate_rows -> promote_to_fact -> вывести итог:
    #   "Лист Исполнители: всего 2230, загружено N, отвергнуто M, дублей K"
    # commit на каждый лист отдельно, при ошибке листа - rollback и продолжай со следующим.
    raise NotImplementedError


if __name__ == "__main__":
    # TODO(студент): разбор аргументов: путь обязателен, период по умолчанию '2026-11'
    # взять из имени файла (там "... Production 11-2026.xlsx") или спросить отдельным флагом.
    # Ошибки выводить человекочитаемым сообщением, exit code 1.
    run_import(*sys.argv[1:])
