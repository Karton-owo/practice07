from datetime import date
import pytest

from app.database import SessionLocal
from app.importer import promote_to_fact
from app.models import Employee, ImportBatch, Rate, StgRates


@pytest.fixture
def db_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def test_promote_rates_scd2_lifecycle(db_session):
    """
    Проверяет полный цикл SCD-2 для ставок:
    1) декабрь -> ноябрь (задним числом) = отказ без дублей в сообщении, декабрь цел;
    2) декабрь -> январь (вперёд) = декабрь закрыт (2026-12-31), открыта только январская ставка;
    3) повтор января = идемпотентность (loaded=0, skipped=1).
    """
    # На случай предыдущего прерванного запуска подчищаем тестовые хвосты
    old_emp = db_session.query(Employee).filter(Employee.jira_login.in_(["test_scd2_user", "test scd2 user"])).first()
    if old_emp:
        db_session.query(Rate).filter_by(employee_id=old_emp.id).delete()
        db_session.delete(old_emp)
    db_session.query(ImportBatch).filter(
        ImportBatch.file_name.in_(["rates_12-2026.xlsx", "rates_11-2026.xlsx", "rates_01-2027.xlsx"])
    ).delete(synchronize_session=False)
    db_session.commit()

    emp = Employee(
        jira_login="test scd2 user",
        full_name="Test SCD2 User",
        email="test_scd2_user@example.local",
        role="developer",
    )
    db_session.add(emp)
    db_session.flush()

    batch_dec = ImportBatch(file_name="rates_12-2026.xlsx", sheet_name="зп в час", rows_total=1, rows_loaded=1)
    batch_nov = ImportBatch(file_name="rates_11-2026.xlsx", sheet_name="зп в час", rows_total=2, rows_loaded=2)
    batch_jan = ImportBatch(file_name="rates_01-2027.xlsx", sheet_name="зп в час", rows_total=1, rows_loaded=1)
    db_session.add_all([batch_dec, batch_nov, batch_jan])
    db_session.flush()

    db_session.add_all([
        StgRates(
            batch_id=batch_dec.id,
            row_num=1,
            raw_assignee="Test SCD2 User",
            raw_salary="168000",
            raw_hourly_cost="1000",
            row_hash="hash_dec_1",
            is_valid=True,
        ),
        StgRates(
            batch_id=batch_nov.id,
            row_num=1,
            raw_assignee="Test SCD2 User",
            raw_salary="150000",
            raw_hourly_cost="900",
            row_hash="hash_nov_1",
            is_valid=True,
        ),
        StgRates(
            batch_id=batch_nov.id,
            row_num=2,
            raw_assignee="Test SCD2 User",
            raw_salary="150000",
            raw_hourly_cost="900",
            row_hash="hash_nov_2",
            is_valid=True,
        ),
        StgRates(
            batch_id=batch_jan.id,
            row_num=1,
            raw_assignee="Test SCD2 User",
            raw_salary="180000",
            raw_hourly_cost="1071.43",
            row_hash="hash_jan_1",
            is_valid=True,
        ),
    ])
    db_session.commit()

    try:
        # 1. Загружаем декабрь 2026
        loaded_dec, skipped_dec = promote_to_fact(db_session, batch_dec.id, period_str="2026-12-01")
        assert loaded_dec == 1
        assert skipped_dec == 0

        # 2. Попытка загрузить ноябрь 2026 задним числом -> отказ, человек упомянут ровно 1 раз
        with pytest.raises(ValueError) as exc_info:
            promote_to_fact(db_session, batch_nov.id, period_str="2026-11-01")

        err_msg = str(exc_info.value)
        assert "уже открыта ставка с 2026-12-01" in err_msg
        assert err_msg.count("Test SCD2 User") == 1

        # Декабрьская ставка осталась нетронутой
        rates_after_nov = db_session.query(Rate).filter_by(employee_id=emp.id).all()
        assert len(rates_after_nov) == 1
        assert rates_after_nov[0].valid_from == date(2026, 12, 1)
        assert rates_after_nov[0].valid_to is None

        # 3. Загружаем январь 2027 -> декабрь закрывается 2026-12-31, январь становится активным
        loaded_jan, skipped_jan = promote_to_fact(db_session, batch_jan.id, period_str="2027-01-01")
        assert loaded_jan == 1
        assert skipped_jan == 0

        rates_after_jan = (
            db_session.query(Rate)
            .filter_by(employee_id=emp.id)
            .order_by(Rate.valid_from)
            .all()
        )
        assert len(rates_after_jan) == 2
        assert rates_after_jan[0].valid_from == date(2026, 12, 1)
        assert rates_after_jan[0].valid_to == date(2026, 12, 31)
        assert rates_after_jan[1].valid_from == date(2027, 1, 1)
        assert rates_after_jan[1].valid_to is None

        # 4. Повторный прогон января -> идемпотентность (loaded=0, skipped=1)
        loaded_jan_repeat, skipped_jan_repeat = promote_to_fact(
            db_session, batch_jan.id, period_str="2027-01-01"
        )
        assert loaded_jan_repeat == 0
        assert skipped_jan_repeat == 1
    finally:
        db_session.rollback()
        db_session.query(Rate).filter_by(employee_id=emp.id).delete()
        db_session.query(ImportBatch).filter(
            ImportBatch.id.in_([batch_dec.id, batch_nov.id, batch_jan.id])
        ).delete()
        db_session.query(Employee).filter_by(id=emp.id).delete()
        db_session.commit()
