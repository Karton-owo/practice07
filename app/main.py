from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.database import get_db
from app import models
from pydantic import BaseModel, EmailStr 

app = FastAPI(title="Jira Analytics API")

class EmployeeCreate(BaseModel):
    jira_login: str
    full_name: str
    email: EmailStr

@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/employees")
def list_employees(db: Session = Depends(get_db)):
    return db.query(models.Employee).all()

@app.post("/employees", status_code=201)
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

