"""
Фикстуры для HTTP-тестов.

Проблема, которую решаем: тесты пишут в ДЕВ-БД (uvicorn тот же процесс,
SessionLocal одна на всех), и каждая uuid-лока оставляет в employees
мусор, который через 10 прогонов превращает GET /employees в 50 записей
мусора. Фикстура чистит за тестами его по префиксам.

Ограничение (писать в отчёт как осознанный долг): идеал - отдельная
тестовая БД или транзакция с откатом; на учебном проекте допустимо и так,
но "тест = чистая БД + свои данные" мы обеспечиваем именно этим.
"""
import pytest
from sqlalchemy import text

from app.database import engine


@pytest.fixture(autouse=True)
def _cleanup_test_rows():
    yield
    # префиксы тестовых сущностей (см. tests/test_*): только они и удаляем
    with engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM allocation_rules WHERE general_project_id IN "
            "(SELECT id FROM projects WHERE name LIKE 'test\\_alloc\\_%') "
            "OR target_project_id IN "
            "(SELECT id FROM projects WHERE name LIKE 'test\\_alloc\\_%')"
        ))
        conn.execute(text(
            "DELETE FROM projects WHERE name LIKE 'test\\_alloc\\_%'"
        ))
        conn.execute(text(
            "DELETE FROM rates WHERE employee_id IN "
            "(SELECT id FROM employees WHERE jira_login LIKE 'test\\_%' "
            "OR jira_login LIKE 'rt\\_%' OR jira_login LIKE 'other\\_%')"
        ))
        conn.execute(text(
            "DELETE FROM employees WHERE jira_login LIKE 'test\\_%' "
            "OR jira_login LIKE 'rt\\_%' OR jira_login LIKE 'other\\_%'"
        ))
