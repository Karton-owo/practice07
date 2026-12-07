"""
Заполнение справочника employees из выгрузки Марии (seed).

Запуск:
    docker compose exec app python -m app.seed /tmp/input.xlsx

Порядок работы: заполняй TODO по одному (1 -> 2 -> 3) и после каждого
запускай команду выше - она покажет, на каком месте упала.
"""
import sys

import pandas as pd
from sqlalchemy.exc import SQLAlchemyError

from app.database import SessionLocal
from app import models

# Колонки с ФИО и ролью отличаются: листы трудозатрат - по-русски,
# лист ставок - по-английски. Собираем людей со всех трёх: в листе
# «зп в час» есть сотрудники без worklog'ов, и их ставки тоже нужно
# импортировать (а без записи в employees валидация их забракует).
SOURCE_COLUMNS = {
    "Исполнители": ("исполнитель", "роль"),
    "ПМ": ("исполнитель", "роль"),
    "зп в час": ("assignee", "role"),
}


# .local - зарезервированный TLD: его отклоняет email-validator на POST /employees
# (seed пишет напрямую в БД и прошёл бы, но тогда такой сотрудник не обновляется
#  через API, и тесты с ним падают). Плейсхолдеры - в валидной зоне .com.
EMAIL_DOMAIN = "example.com"


def normalize(name: str) -> str:
    """Единое правило приведения имени к логину (то же, что в API-валидаторе)."""
    return name.strip().lower()


def read_people(path: str) -> list[tuple[str, str | None]]:
    """Собирает уникальные пары (исполнитель, роль) со всех листов выгрузки."""
    frames = []
    with pd.ExcelFile(path) as xl:
        for sheet, (name_col, role_col) in SOURCE_COLUMNS.items():
            if sheet not in xl.sheet_names:
                continue
            df = pd.read_excel(xl, sheet_name=sheet, dtype=str)
            if name_col not in df.columns:
                continue
            if role_col not in df.columns:
                df[role_col] = None
            df = df[[name_col, role_col]].dropna(subset=[name_col])
            df = df.rename(columns={name_col: "исполнитель", role_col: "роль"})
            frames.append(df)

    if not frames:
        return []

    # Склеиваем листы и убираем дубликаты
    people = pd.concat(frames).drop_duplicates()

    result = []
    for _, row in people.iterrows():
        name = row["исполнитель"]
        # Роль тоже очищаем от пробелов, если она есть. Если пустая -> None
        role = row["роль"].strip() if pd.notna(row["роль"]) else None
        result.append((name, role))

    return result


def seed(db, people: list[tuple[str, str | None]]) -> int:
    """Создаёт отсутствующих сотрудников. Возвращает сколько создали."""
    existing = {row.jira_login for row in db.query(models.Employee.jira_login)}
    created = 0
    try:
        for name, role in people:
            login = normalize(name)
            if login in existing:
                continue
            
            db.add(models.Employee(
                jira_login=login, 
                full_name=name.strip(),
                email=f"{login}@{EMAIL_DOMAIN}", 
                role=role
            ))
            existing.add(login)
            created += 1
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return created


if __name__ == "__main__":
    # 1. Берем путь из аргументов командной строки, либо дефолтный
    path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/input.xlsx"
    
    # 2. Открываем сессию БД
    db = SessionLocal()
    try:
        # 3. Читаем людей из файла (вот здесь people получает значение!)
        people = read_people(path)
        
        # 4. Запускаем сидинг
        created = seed(db, people)
        
        # 5. Выводим результат
        print(f"уникальных людей: {len(people)}, создано: {created}")
    finally:
        # 6. Обязательно закрываем сессию
        db.close()
