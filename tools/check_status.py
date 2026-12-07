"""
Сверка «что заявлено» с «что реально» — канал проверки для команды.

Заявки живут в docs/STATUS.md, факт проверяется здесь: PostgreSQL
(триггеры, функции, колонки вьюх), HTTP API, файлы (nginx, бэкап).
Галочка в STATUS.md без подтверждения этим скриптом не считается.

Запуск:
    docker compose exec app python -m tools.check_status
    docker compose exec app python -m tools.check_status --tests
    docker compose exec app python -m tools.check_status --url http://localhost:8000
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from sqlalchemy import text

from app.database import SessionLocal

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URL = "http://127.0.0.1:8000"

OK, FAIL, MANUAL = "✅", "❌", "ℹ️"


def check(cid: str, title: str, owner: str, ok: bool | None, detail: str = ""):
    """ok=None — проверить автоматически нельзя, нужен человек."""
    status = MANUAL if ok is None else (OK if ok else FAIL)
    return {"id": cid, "title": title, "owner": owner, "status": status, "detail": detail}


def fetch_openapi(base_url: str) -> dict:
    with urllib.request.urlopen(f"{base_url}/openapi.json", timeout=10) as resp:
        return json.load(resp)


def fetch_page(base_url: str, path: str) -> str:
    with urllib.request.urlopen(f"{base_url}{path}", timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def db_scalar(session, sql: str, **params):
    return session.execute(text(sql), params).scalar()


def db_columns(session, table: str) -> set[str]:
    rows = session.execute(
        text(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :t
            """
        ),
        {"t": table},
    ).all()
    return {r[0] for r in rows}


def find_files(*patterns: str) -> list[Path]:
    found: list[Path] = []
    for pattern in patterns:
        found.extend(
            p for p in ROOT.glob(pattern)
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts
        )
    return found


def git(*args: str) -> str | None:
    """git есть только на хосте; в slim-образе его нет — тогда None."""
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), *args],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def collect(checks: list[dict], base_url: str) -> tuple[list[dict], object]:
    session = SessionLocal()
    try:
        # --- K2: триггеры целостности (индивидуальное задание) ---
        triggers = db_scalar(
            session,
            """
            SELECT count(*)
            FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE NOT t.tgisinternal AND n.nspname = 'public'
            """,
        ) or 0
        checks.append(check(
            "K2", "3 триггера целостности", "Крис", triggers >= 3,
            f"триггеров в БД: {triggers}",
        ))

        # --- K3: функции поиска (не члены расширений, не trigger-функции) ---
        functions = db_scalar(
            session,
            """
            SELECT count(*)
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            LEFT JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e'
            WHERE n.nspname = 'public'
              AND d.objid IS NULL
              AND p.prorettype <> 'trigger'::regtype
            """,
        ) or 0
        checks.append(check(
            "K3", "3 функции поиска по критериям", "Крис", functions >= 3,
            f"своих функций: {functions}",
        ))

        # --- K1: аллокация общих проектов в отчёте стоимости ---
        cost_cols = db_columns(session, "v_project_cost")
        needed = {"hours_from_general", "total_hours", "total_cost"}
        checks.append(check(
            "K1", "Аллокация общих проектов (вьюха)", "Крис", needed <= cost_cols,
            "колонки: " + (", ".join(sorted(cost_cols)) or "нет"),
        ))

        stats = session.execute(text(
            """
            SELECT (SELECT count(*) FROM employees),
                   (SELECT count(*) FROM projects),
                   (SELECT count(*) FROM fact_hours),
                   (SELECT count(*) FROM rates),
                   (SELECT count(*) FROM absences)
            """
        )).one()
    finally:
        session.close()

    # --- L1: API отсутствий ---
    try:
        spec = fetch_openapi(base_url)
        paths = spec.get("paths", {})
        absences = paths.get("/absences", {})
        ok_absences = "get" in absences and "post" in absences
        detail_absences = "эндпоинты: " + (", ".join(sorted(k.upper() for k in absences)) or "нет")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
        ok_absences, detail_absences = False, f"API недоступен: {exc}"
    checks.append(check("L1", "API отсутствий /absences", "Лиза", ok_absences, detail_absences))

    # --- L2: колонки отчёта стоимости в UI ---
    expected_headers = ("Собственные часы", "Часы из общих", "Итого часов", "Итого стоимость")
    try:
        page = fetch_page(base_url, "/report/cost")
        missing = [h for h in expected_headers if h not in page]
        checks.append(check(
            "L2", "Отчёт стоимости: 4 колонки по ТЗ", "Лиза", not missing,
            "не найдено: " + ", ".join(missing) if missing else "все колонки на месте",
        ))
    except (urllib.error.URLError, TimeoutError) as exc:
        checks.append(check("L2", "Отчёт стоимости: 4 колонки по ТЗ", "Лиза", False, f"страница: {exc}"))

    # --- K4: бэкап ---
    backup_files = [p for p in find_files("tools/*backup*", "scripts/*backup*", "deploy/*backup*")
                    if "pg_dump" in p.read_text(encoding="utf-8", errors="ignore")]
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8", errors="ignore")
    scheduled = ("cron" in compose.lower()) or any(
        p.name in {"crontab", "cron.d"} or "cron" in p.name.lower()
        for p in find_files("deploy/*", "docker/*", "tools/*")
    )
    checks.append(check(
        "K4", "Бэкап БД: скрипт + расписание", "Крис", bool(backup_files) and scheduled,
        f"скрипт: {backup_files[0].name if backup_files else 'нет'}, "
        f"расписание: {'есть' if scheduled else 'нет'}",
    ))

    # --- L3: nginx ---
    nginx_conf = [p for p in find_files("deploy/*nginx*", "nginx/*", "**/nginx*.conf")
                  if "proxy_pass" in p.read_text(encoding="utf-8", errors="ignore")]
    checks.append(check(
        "L3", "Nginx reverse-proxy", "Лиза", bool(nginx_conf),
        nginx_conf[0].as_posix() if nginx_conf else "конфиг с proxy_pass не найден",
    ))

    # --- L4: отчёт/презентация/дневник — только руками ---
    checks.append(check(
        "L4", "Отчёт, презентация, дневник", "Лиза", None,
        "проверяется глазами: разделы заполнены",
    ))

    # --- Данные ---
    checks.append(check(
        "D2", "Люди из ставок есть в employees", "Лиза", None,
        "сверить лист «зп в час» со справочником",
    ))

    return checks, stats


def print_report(checks: list[dict], stats) -> None:
    print("\n| ID | Проверка | Кто | Статус | Детали |")
    print("|---|---|---|---|---|")
    for c in checks:
        print(f"| {c['id']} | {c['title']} | {c['owner']} | {c['status']} | {c['detail']} |")

    ok = sum(1 for c in checks if c["status"] == OK)
    bad = sum(1 for c in checks if c["status"] == FAIL)
    manual = sum(1 for c in checks if c["status"] == MANUAL)
    print(f"\nИтог: ✅ {ok} · ❌ {bad} · ℹ️ {manual}")

    if stats is not None:
        print(
            f"Данные: сотрудников {stats[0]}, проектов {stats[1]}, "
            f"фактов часов {stats[2]}, ставок {stats[3]}, отсутствий {stats[4]}"
        )

    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch:
        dirty = git("status", "--porcelain") or ""
        ahead = git("rev-list", "--count", "@{u}..HEAD")
        print(
            f"Git: ветка {branch}, "
            f"{'есть незакоммиченное' if dirty else 'дерево чистое'}, "
            f"не отправлено коммитов: {ahead if ahead is not None else '?'}"
        )

    if bad:
        print("\nЕсть ❌: галочки в docs/STATUS.md по этим строкам ставить нельзя.")
        sys.exit(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверка статуса работ по docs/STATUS.md")
    parser.add_argument("--url", default=DEFAULT_URL, help="базовый URL приложения")
    parser.add_argument("--tests", action="store_true", help="дополнительно прогнать pytest")
    args = parser.parse_args(argv)

    checks, stats = collect([], args.url)
    print_report(checks, stats)

    if args.tests:
        print("\nЗапуск тестов…")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"], cwd=ROOT, check=False
        )
        return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
