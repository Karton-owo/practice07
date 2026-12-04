"""
Валидация строк staging (stg_fact_hours / stg_rates): выставляет is_valid + error_msg.

Зона Isakova. Идемпотентна: повторный вызов по тому же batch пересчитывает флаги.

Ручной прогон (без перезапуска импорта!) - по каждому батчу:
    docker compose exec app python -m app.validate 1 Исполнители
    docker compose exec app python -m app.validate 2 ПМ
    docker compose exec app python -m app.validate 3 rates
"""
import sys

import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.database import SessionLocal
from app.models import Employee, StgFactHours, StgRates

# Отчётный месяц для листов-сводок (ПМ). Потом возьмём из имени файла.
REPORT_PERIOD = "2026-11-01"


def parse_hours(raw: str | None) -> float | None:
    """'1,5' -> 1.5; '3d 4h'/''/None -> None. Мусор НЕ ронять - возвращать None."""
    if raw is None or not str(raw).strip():
        return None
    s = str(raw).strip().replace(",", ".")
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def parse_date(raw: str | None) -> str | None:
    """Любой формат -> 'YYYY-MM-DD' или None. 31.02.2026 -> None (несуществующая)."""
    if raw is None or not str(raw).strip():
        return None
    dt = pd.to_datetime(str(raw).strip(), errors="coerce")
    return None if pd.isna(dt) else dt.strftime("%Y-%m-%d")


def _check_numeric_field(raw: str | None, field_label: str) -> str | None:
    """Вспомогательная проверка числового поля: различает пустоту, не число и <= 0."""
    if raw is None or not str(raw).strip():
        return f"{field_label}: пусто"
    s = str(raw).strip().replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return f"{field_label}: не число"
    if v <= 0:
        return f"{field_label}: <= 0"
    return None


def validate_batch(db, batch_id: int, sheet: str) -> tuple[int, int, dict]:
    """Прогоняет проверки по строкам батча, пишет is_valid/error_msg.

    Возвращает (valid, invalid, {"часы: не число": 12, ...}) для лога/чата с Крик.
    """
    model = StgRates if sheet == "rates" else StgFactHours
    rows = db.scalars(select(model).where(model.batch_id == batch_id)).all()

    # Читаем всех сотрудников один раз множеством (без N+1 запросов)
    known_logins = set(db.scalars(select(Employee.jira_login)).all())

    valid_count = 0
    invalid_count = 0
    counters: dict[str, int] = {}

    for r in rows:
        errors: list[str] = []

        if sheet == "rates":
            raw_salary = getattr(r, "raw_salary", None)
            # ВАЖНО: ошибки складываем в список errors - также, как в ветке фактов.
            # Пустой оклад - НЕ битая строка, а "заполни в справочнике": отдельный
            # статус (см. docs/rate_validation_todo.md), и он тоже идёт в errors.
            if not raw_salary or str(raw_salary).strip() == "":
                errors.append("salary: пусто (заполнить в справочнике)")
            else:
                try:
                    salary_val = float(str(raw_salary).replace(",", "."))
                    if salary_val <= 0:
                        errors.append("salary: <= 0")
                except ValueError:
                    errors.append("salary: не число")
        else:
            # 1. Проверка часов
            hours_err = _check_numeric_field(getattr(r, "raw_hours", None), "часы")
            if hours_err:
                errors.append(hours_err)

            # 2. Проверка даты (только для листа Исполнители)
            if sheet == "Исполнители":
                if parse_date(getattr(r, "raw_work_date", None)) is None:
                    errors.append("date: не парсится/отсутствует")

            # 3. Проверка исполнителя по справочнику employees
            raw_assignee = getattr(r, "raw_assignee", None)
            login = str(raw_assignee).strip().lower() if raw_assignee is not None else ""
            if not login or login not in known_logins:
                errors.append("assignee: нет в employees")

        r.is_valid = len(errors) == 0
        r.error_msg = "; ".join(errors) if errors else None

        if r.is_valid:
            valid_count += 1
        else:
            invalid_count += 1
            for err in errors:
                counters[err] = counters.get(err, 0) + 1

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise

    return valid_count, invalid_count, counters


if __name__ == "__main__":
    batch_id = int(sys.argv[1])
    sheet = sys.argv[2]

    db = SessionLocal()
    try:
        v, i, counters = validate_batch(db, batch_id, sheet)
        print(f"valid={v}, invalid={i}, по типам: {counters}")
    finally:
        db.close()
