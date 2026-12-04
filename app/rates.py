"""
Общий модуль управления ставками сотрудников (SCD-2) для импортера и API (POST /rates).

Контракт целостности истории:
Ставки за период X (valid_from) импортируются или создаются только если ни у одного
из целевых сотрудников нет открытой ставки с valid_from > X или закрытой ставки с valid_to >= X;
иначе — явный отказ (ValueError) с уникальным списком конфликтующих записей.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models import Employee, Rate


@dataclass(frozen=True)
class RateInput:
    employee_id: int
    monthly_salary: Decimal
    hourly_cost: Decimal | None = None
    norm_hours: Decimal | None = None


def calc_norm_hours(
    monthly_salary: Decimal,
    hourly_cost: Decimal | None = None,
    explicit_norm: Decimal | None = None,
) -> Decimal:
    """Вычисляет норму часов из оклада и стоимости часа либо возвращает переданную/дефолтную (168.00)."""
    if explicit_norm is not None:
        return Decimal(explicit_norm).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if hourly_cost is not None and Decimal(hourly_cost) > 0:
        return (Decimal(monthly_salary) / Decimal(hourly_cost)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return Decimal("168.00")


def open_prev_and_insert(
    session: Session,
    items: list[RateInput],
    valid_from: date,
) -> tuple[int, int, int]:
    """
    Пакетный перенос ставок по схеме SCD-2:
    1. Проверяет отсутствие открытых ставок с valid_from > X и закрытых ставок с valid_to >= X.
       При конфликте поднимает ValueError без изменения БД (rollback на стороне вызывающего кода).
    2. Закрывает предыдущие открытые периоды (valid_to = valid_from - 1 день) и делает flush(),
       чтобы EXCLUDE USING gist видел уже закрытые интервалы до вставки новых.
    3. Идемпотентно вставляет новые ставки (пропускает дубли за тот же valid_from).

    Возвращает кортеж: (loaded_count, closed_prev_count, skipped_count).
    """
    if not items:
        return 0, 0, 0

    emp_ids = list({item.employee_id for item in items})

    # 1. Детект конфликтов. Точное совпадение valid_from - НЕ конфликт: это
    #    перезагрузка того же отчётного месяца, шаг 3 пропустит такие ставки
    #    как дубли (idempotent re-import). Конфликт - только если история
    #    накрывает X неравно: открытая ставка позже X или закрытый период,
    #    который простирается за X.
    conflicts = (
        session.query(Rate.id, Rate.valid_from, Rate.valid_to, Employee.full_name, Employee.jira_login)
        .join(Employee, Employee.id == Rate.employee_id)
        .filter(
            Rate.employee_id.in_(emp_ids),
            or_(
                and_(Rate.valid_to.is_(None), Rate.valid_from > valid_from),
                and_(Rate.valid_to.isnot(None), Rate.valid_to >= valid_from,
                     Rate.valid_from != valid_from),
            ),
        )
        .distinct()
        .order_by(Employee.full_name, Rate.valid_from, Rate.id)
        .all()
    )

    if conflicts:
        lines = []
        for row in conflicts:
            if row.valid_to is None:
                lines.append(
                    f"  - {row.full_name} ({row.jira_login}): уже открыта ставка с {row.valid_from} (rates.id={row.id})"
                )
            else:
                lines.append(
                    f"  - {row.full_name} ({row.jira_login}): период {row.valid_from}..{row.valid_to} "
                    f"пересекается с {valid_from} (rates.id={row.id})"
                )
        details = "\n".join(lines)
        rate_ids = ", ".join(str(row.id) for row in conflicts)
        raise ValueError(
            f"Нельзя добавить ставки за {valid_from:%Y-%m}: "
            f"обнаружены конфликтующие периоды ставок:\n{details}\n"
            f"Чтобы ввезти {valid_from:%Y-%m} — сначала уберите или скорректируйте конфликтующие ставки "
            f"(таблица rates, id={rate_ids})."
        )

    # 2. Закрываем предыдущие открытые периоды (valid_from < valid_from) и фиксируем в БД через flush()
    prev_valid_to = valid_from - timedelta(days=1)
    closed_count = (
        session.query(Rate)
        .filter(
            Rate.employee_id.in_(emp_ids),
            Rate.valid_to.is_(None),
            Rate.valid_from < valid_from,
        )
        .update({"valid_to": prev_valid_to}, synchronize_session=False)
    )
    session.flush()

    # 3. Идемпотентная вставка новых ставок
    existing_emp_ids = {
        row[0]
        for row in session.query(Rate.employee_id)
        .filter(Rate.employee_id.in_(emp_ids), Rate.valid_from == valid_from)
        .all()
    }

    loaded_count = 0
    skipped_count = 0
    for item in items:
        if item.employee_id in existing_emp_ids:
            skipped_count += 1
            continue

        norm = calc_norm_hours(item.monthly_salary, item.hourly_cost, item.norm_hours)
        session.add(
            Rate(
                employee_id=item.employee_id,
                monthly_salary=item.monthly_salary,
                norm_hours=norm,
                valid_from=valid_from,
                valid_to=None,
            )
        )
        existing_emp_ids.add(item.employee_id)
        loaded_count += 1

    session.flush()
    return loaded_count, closed_count, skipped_count


def upsert_rate(
    session: Session,
    item: RateInput,
    valid_from: date,
) -> tuple[bool, bool]:
    """
    Обёртка для единичного создания ставки (для эндпоинта POST /rates).
    Возвращает (inserted: bool, closed_prev: bool).
    """
    loaded, closed, _ = open_prev_and_insert(session, [item], valid_from=valid_from)
    return loaded > 0, closed > 0
