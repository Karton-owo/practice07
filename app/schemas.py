"""Pydantic-схемы для ставок (POST /rates).

Отделены от main.py сознательно: схемы переиспользуются роутером и тестами.
GENERATED-колонка hourly_rate отдаётся наружу как evidence, что ставка
считается БД, а не приложением.
"""
from datetime import date
from decimal import Decimal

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
