"""HTTP-слой ставок: /rates, /rates/current, /rates/history.

ВАЖНО про запуск (исторические грабли проекта): точка входа uvicorn -
файл main.py в КОРНЕ репо (`uvicorn main:app`), а НЕ app/main.py. Поэтому
роуты объявлены на APIRouter и подключаются include_router() в обоих
main-файлах. Сам SCD-2 код (upsert/закрытие периода) не здесь - он в
app/rates.py (зона Крис), трогать его в этом файле нельзя.
"""
from datetime import date as date_type

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import rates as rates_service
from app.database import get_db
from app import models
from app.schemas import RateCreate, RateOut

router = APIRouter()


@router.post("/rates", response_model=RateOut, status_code=201)
def create_rate(payload: RateCreate, db: Session = Depends(get_db)):
    """
    Ставит сотруднику ставку с даты valid_from, закрывая предыдущую
    (valid_to = valid_from - 1). Пересечение истории -> 409.
    """
    if db.get(models.Employee, payload.employee_id) is None:
        raise HTTPException(404, "Сотрудник не найден")

    item = rates_service.RateInput(
        employee_id=payload.employee_id,
        monthly_salary=payload.monthly_salary,
        norm_hours=payload.norm_hours,
    )
    try:
        rates_service.upsert_rate(db, item, valid_from=payload.valid_from)
        db.commit()  # одна транзакция: закрытие старой + вставка новой
    except ValueError as e:
        # сервисный слой отказался из-за пересекающихся периодов истории
        db.rollback()
        raise HTTPException(409, str(e))
    except IntegrityError:
        # последняя линия обороны: EXCLUDE gist в БД
        db.rollback()
        raise HTTPException(409, "Конфликт периодов ставок")

    # upsert_rate объект не возвращает; upsert идемпотентен - ставка на
    # valid_from ровно одна, достаём её тем же фильтром
    rate = (
        db.query(models.Rate)
        .filter_by(employee_id=payload.employee_id, valid_from=payload.valid_from)
        .first()
    )
    return rate


@router.get("/rates/current/{employee_id}", response_model=RateOut)
def current_rate(
    employee_id: int,
    on_date: date_type | None = Query(None, description="Дата среза, по умолчанию сегодня"),
    db: Session = Depends(get_db),
):
    """Ставка, действовавшая на дату: valid_from <= дата <= valid_to (или открытая)."""
    check = on_date or date_type.today()
    rate = (
        db.query(models.Rate)
        .filter(
            models.Rate.employee_id == employee_id,
            models.Rate.valid_from <= check,
            (models.Rate.valid_to.is_(None)) | (models.Rate.valid_to >= check),
        )
        .first()
    )
    if rate is None:
        raise HTTPException(404, "Действующая ставка не найдена")
    return rate


@router.get("/rates/history/{employee_id}", response_model=list[RateOut])
def rate_history(employee_id: int, db: Session = Depends(get_db)):
    """Вся история ставок сотрудника по датам."""
    return (
        db.query(models.Rate)
        .filter(models.Rate.employee_id == employee_id)
        .order_by(models.Rate.valid_from)
        .all()
    )
