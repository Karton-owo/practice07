from fastapi import FastAPI, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.database import get_db
from app import models
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

app = FastAPI(title="Jira Analytics API")

# Страницы для людей (форма загрузки, отчёты) - один процесс, один порт.
from app.ui import router as ui_router  # noqa: E402  (после app: циклических импортов нет)
app.include_router(ui_router)

# Отсутствия: роутер общий с корневым main.py (uvicorn стартует его, но
# часть тестов импортирует именно app.main - набор роутов обязан совпадать).
from app.absences_api import router as absences_router  # noqa: E402
app.include_router(absences_router)

# Правила аллокации общих проектов (ТЗ 2.4): роутер общий с корневым main.py.
from app.allocation_api import router as allocation_router  # noqa: E402
app.include_router(allocation_router)

# Ставки: CRUD поверх общего SCD-2 сервиса (app/rates.py - зона Крис).
from app import rates as rates_service  # noqa: E402
from app.schemas import RateCreate, RateOut  # noqa: E402
from datetime import date as date_type


# --- 1. СНАЧАЛА ВСЕ МОДЕЛИ (Pydantic) ---

class EmployeeCreate(BaseModel):
    jira_login: str = Field(..., min_length=1)
    full_name: str = Field(..., min_length=1)
    email: EmailStr
    role: str = Field(..., min_length=1)

    # Очищаем ВСЕ текстовые поля от пробелов
    @field_validator("jira_login", "full_name", "role", mode="before")
    @classmethod
    def strip_strings(cls, v):
        if isinstance(v, str):
            return v.strip()
        return v

    # Отдельно приводим логин к нижнему регистру (strip уже сделан выше)
    @field_validator("jira_login", mode="before")
    @classmethod
    def normalize_login(cls, v):
        if isinstance(v, str):
            return v.lower()
        return v

class EmployeeOut(BaseModel):
    id: int
    jira_login: str
    full_name: str
    email: str
    # ВАЖНО: role в БД nullable, поэтому здесь тоже должен быть Optional
    role: str | None = None

    model_config = ConfigDict(from_attributes=True)


# --- 2. ПОТОМ МАРШРУТЫ (Эндпоинты) ---

@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/employees", response_model=list[EmployeeOut])
def list_employees(db: Session = Depends(get_db)):
    return db.query(models.Employee).all()

@app.post("/employees", response_model=EmployeeOut, status_code=201)
def create_employee(payload: EmployeeCreate, db: Session = Depends(get_db)):
    emp = models.Employee(**payload.model_dump())
    db.add(emp)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "Сотрудник с таким логином или email уже существует")
    db.refresh(emp)
    return emp

@app.get("/employees/{employee_id}", response_model=EmployeeOut)
def get_employee(employee_id: int, db: Session = Depends(get_db)):
    emp = db.get(models.Employee, employee_id)
    if emp is None:
        raise HTTPException(status_code=404, detail="Сотрудник не найден")
    return emp


# --- 3. СТАВКИ (SCD-2 логика в app/rates.py, здесь только HTTP-слой) ---

@app.post("/rates", response_model=RateOut, status_code=201)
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


@app.get("/rates/current/{employee_id}", response_model=RateOut)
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


@app.get("/rates/history/{employee_id}", response_model=list[RateOut])
def rate_history(employee_id: int, db: Session = Depends(get_db)):
    """Вся история ставок сотрудника по датам."""
    return (
        db.query(models.Rate)
        .filter(models.Rate.employee_id == employee_id)
        .order_by(models.Rate.valid_from)
        .all()
    )
