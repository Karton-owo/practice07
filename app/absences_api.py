"""HTTP-слой отсутствий: /absences.

ВАЖНО про запуск (те же грабли, что у ставок): uvicorn стартует корневой
`main.py` (`uvicorn main:app`), но часть тестов импортирует `app.main`.
Поэтому роуты объявлены на APIRouter и подключаются в обоих main-файлах.

Отсутствие = один день, часы не храним: их даёт производственный календарь
(см. `absences` и `v_utilization` в миграциях 0003/0007).
"""
from datetime import date as date_type

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models
from app.database import get_db
from app.schemas import AbsenceCreate, AbsenceOut

router = APIRouter()


@router.post("/absences", response_model=AbsenceOut, status_code=201)
def create_absence(payload: AbsenceCreate, db: Session = Depends(get_db)):
    """
    Один день отсутствия. Уникальность (employee_id, absence_date) держит БД:
    два отпуска в один день - ошибка данных, а не "суммируем часы".
    """
    if db.get(models.Employee, payload.employee_id) is None:
        raise HTTPException(404, "Сотрудник не найден")

    row = models.Absence(**payload.model_dump())
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Отсутствие на эту дату уже внесено")
    db.refresh(row)
    return row


@router.get("/absences", response_model=list[AbsenceOut])
def list_absences(
    employee_id: int = Query(..., description="Чей календарь отсутствий"),
    month: str | None = Query(
        None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="Месяц YYYY-MM"
    ),
    db: Session = Depends(get_db),
):
    """Отсутствия сотрудника, при желании - только за месяц (YYYY-MM)."""
    query = db.query(models.Absence).filter(
        models.Absence.employee_id == employee_id
    )
    if month:
        year, month_num = (int(part) for part in month.split("-"))
        start = date_type(year, month_num, 1)
        # Первое число следующего месяца - полуинтервал вместо BETWEEN,
        # чтобы не зависеть от числа дней в месяце
        end = date_type(year + (month_num == 12), month_num % 12 + 1, 1)
        query = query.filter(
            models.Absence.absence_date >= start,
            models.Absence.absence_date < end,
        )
    return query.order_by(models.Absence.absence_date).all()
