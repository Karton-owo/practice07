"""
Отчёт о строках-дублях, которые загрузчик склеил ВНУТРИ файла (до БД).
Хэш пересчитывается теми же правилами, что и в app/importer.py
(make_row_hash), поэтому "пропущено: N" из лога импорта = N групп здесь.

Запуск:  docker compose exec app python -m tools.dup_report /tmp/input.xlsx Исполнители
"""
import hashlib
import json
import sys
from collections import defaultdict

import pandas as pd

# копия _FACT_MAP из importer.py (держать синхронно!)
FACT_MAP = {
    "дата списания времени": "raw_work_date",
    "исполнитель": "raw_assignee",
    "роль": "raw_role",
    "название проекта": "raw_project",
    "классификация проекта": "raw_project_class",
    "ключ задачи": "raw_issue_key",
    "затрачено (ч)": "raw_hours",
}


def row_hash(payload: dict) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.md5(canonical.encode("utf-8")).hexdigest()


def main(path: str, sheet: str) -> None:
    df = pd.read_excel(path, sheet_name=sheet, dtype=str).dropna(how="all")
    df = df.reset_index(drop=True)

    groups: dict[str, list[int]] = defaultdict(list)
    payloads: dict[str, dict] = {}
    for row_num, raw in enumerate(df.to_dict("records"), start=1):
        payload = {dst: raw[src] for src, dst in FACT_MAP.items()}
        h = row_hash(payload)
        groups[h].append(row_num)
        payloads[h] = payload

    dupes = {h: nums for h, nums in groups.items() if len(nums) > 1}
    lost = sum(len(nums) - 1 for nums in dupes.values())
    print(f"лист '{sheet}': строк {len(df)}, групп-дублей {len(dupes)}, "
          f"строк пропущено {lost}\n")
    for h, nums in sorted(dupes.items(), key=lambda kv: kv[1][0]):
        p = payloads[h]
        print(f"hash={h[:8]}… rows={nums}")
        print(f"    {p['raw_work_date']} | {p['raw_assignee']} | "
              f"{p['raw_project']} | {p['raw_issue_key']} | {p['raw_hours']} ч\n")

    print("Вывод: сверь эти номера строк в Excel. Если это два РЕАЛЬНЫХ списания")
    print("(утро/вечер по одной задаче) - потерянные часы, нужен worklog id от Марии;")
    print("если это артефакт выгрузки - склейка корректна, зафиксировать в README.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/input.xlsx",
         sys.argv[2] if len(sys.argv) > 2 else "Исполнители")
