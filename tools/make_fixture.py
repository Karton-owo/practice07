"""
Генератор ТЕСТОВОГО файла, похожего на выгрузку Jira (колонки взяты из COLUMN_MAP
в app/importer.py). Это НЕ файл Марии - это фикстура для разработки load_excel /
validate_rows, пока не получен реальный export.

Запуск (из корня репозитория):
    docker compose cp data/make_fixture.py app:/tmp/mf.py
    docker compose exec app python /tmp/mf.py
    docker compose exec app python -m app.importer /tmp/input.xlsx

Ломанные строки заложены намеренно - importer обязан их отловить в error_msg.
"""
import os

import pandas as pd

OUT = "/tmp/input.xlsx"

EXEC_COLUMNS = [
    "Дата списания времени",
    "Исполнитель",
    "Роль",
    "Название проекта",
    "Классификация проекта",
    "Ключ задачи",
    "Затрачено (ч)",
]

exec_rows = [
    ["01.11.2026", "ivanov", "Разработчик", "Проект А", "Клиентский", "PR-101", "8"],
    ["02.11.2026", "ivanov", "Разработчик", "Проект А", "Клиентский", "PR-102", "1,5"],  # запятая
    ["03.11.2026", "petrov", "Аналитик", "Внутренний", "Внутренний", "IN-7", "3d 4h"],  # не число
    ["04.11.2026", "sidorov", "Тестировщик", "Проект Б", "Клиентский", "PR-201", "6"],   # нет в employees
    ["", "ivanov", "Разработчик", "Проект А", "Клиентский", "PR-103", "2"],              # нет даты
    ["2026-11-05", "ivanov", "Разработчик", "Проект Б", "Клиентский", "PR-104", "4"],    # ISO-дата
    ["31.02.2026", "petrov", "Аналитик", "Проект А", "Клиентский", "PR-105", "5"],       # невозможная дата
    ["06.11.2026", "petrov", "Аналитик", "Общий проект", "Общий", "OP-1", "-3"],         # отрицательно
    [None, None, None, None, None, None, None],                                          # пустая
    ["07.11.2026", "ivanov", "Разработчик", "Проект А", "Клиентский", "PR-106", "7"],
]

PM_COLUMNS = [
    "Исполнитель",
    "Роль",
    "Название проекта",
    "Классификация проекта",
    "Ключ задачи",
    "Затрачено (ч)",
]

pm_rows = [
    ["ivanov", "Разработчик", "Общий проект", "Общий", "OP-10", "40"],
    ["petrov", "Аналитик", "Общий проект", "Общий", "OP-11", "20"],
]

os.makedirs(os.path.dirname(OUT), exist_ok=True)
with pd.ExcelWriter(OUT, engine="openpyxl") as xw:
    pd.DataFrame(exec_rows, columns=EXEC_COLUMNS).to_excel(xw, sheet_name="Исполнители", index=False)
    pd.DataFrame(pm_rows, columns=PM_COLUMNS).to_excel(xw, sheet_name="ПМ", index=False)
print(f"written {OUT}")
