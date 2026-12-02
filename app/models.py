from sqlalchemy import Column, Integer, String, Boolean, Numeric, Date, ForeignKey
from app.database import Base

class Employee(Base):
    __tablename__ = "employees"
    id = Column(Integer, primary_key=True)
    jira_login = Column(String(50), unique=True, nullable=False)
    full_name = Column(String(150), nullable=False)
    email = Column(String(100), unique=True, nullable=False)