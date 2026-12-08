"""
ORM-модели поверх схемы из migrations (единственный источник истины).

Правила, чтобы --autogenerate и `alembic check` не врали:
1. Описаны ВСЕ таблицы схемы: неописанная таблица для autogenerate = "лишняя",
   и он сгенерирует её DROP.
2. Имена и типы колонок совпадают с миграциями буквально (SQLAlchemy сверяет
   строки), включая server_default там, где БД подставляет значение сама.
3. Вычисляемые колонки Postgres (GENERATED ALWAYS AS ... STORED) объявляются
   через Computed: SQLAlchemy знает, что их нельзя ни INSERT, ни UPDATE.
"""
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import postgresql  # noqa: F401  (диалект нужен Postgres-операциям в Index)

from app.database import Base


class Employee(Base):
    __tablename__ = "employees"

    id = Column(Integer, primary_key=True)
    jira_login = Column(String(50), unique=True, nullable=False)
    full_name = Column(String(150), nullable=False)
    email = Column(String(100), unique=True, nullable=False)
    role = Column(String(50))  # роль из выгрузки Jira: атрибут человека (см. 0002)
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class Rate(Base):
    """История ставок (SCD-2): оклад + норма часов, часовая ставка вычисляется БД."""

    __tablename__ = "rates"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    monthly_salary = Column(Numeric(12, 2), nullable=False)
    norm_hours = Column(Numeric(6, 2), nullable=False, server_default=text("168.00"))
    # GENERATED ALWAYS AS (monthly_salary / norm_hours) STORED
    hourly_rate = Column(Numeric(12, 4), Computed("monthly_salary / norm_hours", persisted=True))
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date)

    # Примечание: EXCLUDE USING gist (unique_employee_rate_period) намеренно НЕ описан
    # в моделях: SQLAlchemy его не отражает и не умеет объявить, аAlembic из-за этого
    # считает его "лишним". От фильтрации см. include_object в migrations/env.py.

    __table_args__ = (
        CheckConstraint("monthly_salary >= 0", name="rates_monthly_salary_check"),
        CheckConstraint("norm_hours > 0", name="rates_norm_hours_check"),
    )


class ProjectClass(Base):
    __tablename__ = "project_class"

    id = Column(Integer, primary_key=True)
    name = Column(String(50), unique=True, nullable=False)


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True)
    name = Column(String(150), unique=True, nullable=False)
    class_id = Column(Integer, ForeignKey("project_class.id"))
    is_general = Column(Boolean, server_default=text("false"))


class AllocationRule(Base):
    __tablename__ = "allocation_rules"

    id = Column(Integer, primary_key=True)
    general_project_id = Column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    target_project_id = Column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    weight_coefficient = Column(Numeric(9, 6), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "weight_coefficient >= 0 AND weight_coefficient <= 1",
            name="allocation_rules_weight_coefficient_check",
        ),
        UniqueConstraint(
            "general_project_id", "target_project_id", name="unique_allocation"
        ),
    )


class ProductionCalendar(Base):
    """Производственный календарь: строка = календарный день."""

    __tablename__ = "production_calendar"

    calendar_date = Column(Date, primary_key=True)
    is_working_day = Column(Boolean, nullable=False, server_default=text("true"))
    work_hours = Column(Numeric(4, 2), nullable=False, server_default=text("8.00"))
    description = Column(Text)

    __table_args__ = (
        Index("idx_production_calendar_range", "calendar_date"),
    )


class Absence(Base):
    __tablename__ = "absences"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    absence_type = Column(String(20), nullable=False)
    absence_date = Column(Date, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "absence_type IN ('vacation', 'sick', 'time_off')",
            name="absences_absence_type_check",
        ),
        UniqueConstraint("employee_id", "absence_date", name="unique_employee_absence_date"),
        Index("idx_absences_employee", "employee_id"),
    )


class FactHours(Base):
    """Факт часов: daily-строка (work_date) либо месячная сводка (period)."""

    __tablename__ = "fact_hours"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    project_id = Column(
        Integer, ForeignKey("projects.id", ondelete="RESTRICT"), nullable=False
    )
    work_date = Column(Date)
    period = Column(Date)
    hours_spent = Column(Numeric(5, 2), nullable=False)
    description = Column(Text)
    jira_issue_key = Column(String(50), nullable=False, server_default=text("''"))
    jira_worklog_id = Column(String(32), unique=True, nullable=False)

    __table_args__ = (
        CheckConstraint("hours_spent > 0", name="fact_hours_hours_spent_check"),
        CheckConstraint(
            "work_date IS NOT NULL OR period IS NOT NULL", name="fact_hours_has_time"
        ),
        Index("idx_fact_hours_employee_date", "employee_id", "work_date"),
        Index("idx_fact_hours_project", "project_id"),
        Index(
            "idx_fact_hours_period",
            "period",
            postgresql_where=text("work_date IS NULL"),
        ),
    )


class ImportBatch(Base):
    __tablename__ = "import_batch"

    id = Column(Integer, primary_key=True)
    file_name = Column(String(255), nullable=False)
    sheet_name = Column(String(100), nullable=False)
    imported_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
    rows_total = Column(Integer)
    rows_loaded = Column(Integer)
    rows_rejected = Column(Integer)


class StgFactHours(Base):
    """Сырая строка листа: всё TEXT + хэш; ошибки валидации живут в error_msg."""

    __tablename__ = "stg_fact_hours"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("import_batch.id", ondelete="CASCADE"), nullable=False)
    row_num = Column(Integer, nullable=False)
    raw_work_date = Column(Text)
    raw_assignee = Column(Text)
    raw_role = Column(Text)
    raw_project = Column(Text)
    raw_project_class = Column(Text)
    raw_issue_key = Column(Text)
    raw_hours = Column(Text)
    row_hash = Column(String(32), nullable=False)
    is_valid = Column(Boolean, nullable=False, server_default=text("false"))
    error_msg = Column(Text)

    __table_args__ = (
        UniqueConstraint("batch_id", "row_hash", name="unique_stg_row"),
        Index("idx_stg_batch", "batch_id"),
        Index("idx_stg_valid", "batch_id", "is_valid"),
    )


class StgRates(Base):
    """Сырая строка листа 'зп в час' (см. DDL от Isakova)."""

    __tablename__ = "stg_rates"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("import_batch.id", ondelete="CASCADE"), nullable=False)
    row_num = Column(Integer, nullable=False)
    raw_assignee = Column(Text)
    raw_role = Column(Text)
    raw_salary = Column(Text)
    raw_hourly_cost = Column(Text)
    row_hash = Column(String(32), nullable=False)
    is_valid = Column(Boolean, nullable=False, server_default=text("false"))
    error_msg = Column(Text)

    __table_args__ = (
        UniqueConstraint("batch_id", "row_hash", name="unique_stg_rate"),
        Index("idx_stg_rates_batch", "batch_id"),
    )
