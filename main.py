from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.database import get_db
from app import models
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

app = FastAPI(title="Jira Analytics API")

# Страницы для людей (форма загрузки, отчёты) - один процесс, один порт.
from app.ui import router as ui_router  # noqa: E402  (после app: циклических импортов нет)
app.include_router(ui_router)

# Ставки: HTTP-слой над общим SCD-2 сервисом (app/rates.py - зона Крис).
from app.rates_api import router as rates_router  # noqa: E402
app.include_router(rates_router)

# Отсутствия: отпуска/больничные, уменьшают норму в v_utilization.
from app.absences_api import router as absences_router  # noqa: E402
app.include_router(absences_router)

# Правила аллокации общих проектов (ТЗ 2.4).
from app.allocation_api import router as allocation_router  # noqa: E402
app.include_router(allocation_router)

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
