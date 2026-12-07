"""Pydantic-схемы для ставок (POST /rates) и отсутствий (POST /absences).

Отделены от main.py сознательно: схемы переиспользуются роутером и тестами.
GENERATED-колонка hourly_rate отдаётся наружу как evidence, что ставка
считается БД, а не приложением.
"""
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RateCreate(BaseModel):
    employee_id: int
    monthly_salary: Decimal = Field(..., gt=0, le=10_000_000)
    valid_from: date
    # None = сервис app/rates.py сам выведет норму (или поставит 168)
    norm_hours: Decimal | None = Field(default=None, gt=0, le=260)


class RateOut(BaseModel):
    id: int
    employee_id: int
    monthly_salary: Decimal
    norm_hours: Decimal
    hourly_rate: Decimal  # из GENERATED-колонки, руками не ставится
    valid_from: date
    valid_to: date | None = None

    model_config = ConfigDict(from_attributes=True)


class AbsenceCreate(BaseModel):
    """Одна строка = один день отсутствия (часы не храним: их даёт календарь)."""

    employee_id: int
    # Значения совпадают с CHECK absences_absence_type_check в БД: если
    # добавим новый тип, придётся менять и миграцию, и Literal.
    absence_type: Literal["vacation", "sick", "time_off"]
    absence_date: date


class AbsenceOut(BaseModel):
    id: int
    employee_id: int
    absence_type: str
    absence_date: date

    model_config = ConfigDict(from_attributes=True)
