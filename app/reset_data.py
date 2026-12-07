"""Полная очистка бизнес-данных перед импортом нового файла.

Пользователь включает галочку «Заменить данные прошлого импорта»: старые
факты, ставки, сотрудники, отсутствия, правила аллокации и проекты удаляются,
чтобы «Траты по проектам» и «Утилизация» считались только по новому файлу.

НЕ трогаем справочники, которые не приходят из Excel:
    production_calendar — производственный календарь;
    project_class       — классы проектов.

Порядок DELETE важен: у fact_hours.project_id стоит ON DELETE RESTRICT,
поэтому факты удаляются раньше projects. Остальные FK — CASCADE, но
удаляем явно, чтобы не зависеть от порядка каскадов.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.database import engine

# Отдельный DELETE на таблицу: проще читать и логировать, чем один блок.
DELETE_STATEMENTS = (
    "DELETE FROM fact_hours",
    "DELETE FROM rates",
    "DELETE FROM absences",
    "DELETE FROM allocation_rules",
    "DELETE FROM projects",
    "DELETE FROM employees",
    "DELETE FROM import_batch",  # каскадом уносит stg_fact_hours и stg_rates
)


def _delete_all(conn: Connection) -> None:
    for statement in DELETE_STATEMENTS:
        conn.execute(text(statement))


def reset_business_data(conn: Connection | None = None) -> None:
    """Очищает бизнес-данные. Без conn — одной транзакцией; с conn — в текущей.

    conn нужен тестам: очистку можно выполнить внутри транзакции и откатить,
    не затронув рабочую БД.
    """
    if conn is not None:
        _delete_all(conn)
        return
    with engine.begin() as own_conn:
        _delete_all(own_conn)
