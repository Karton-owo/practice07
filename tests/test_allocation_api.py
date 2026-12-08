"""
API правил аллокации общих проектов (ТЗ 2.4).

Проектов в системе заводят импортом, отдельного POST /projects нет, поэтому
тестовые проекты создаются прямо в БД с префиксом `test_alloc_`; autouse-
фикстура из conftest.py удаляет их после теста (правила уходят каскадом).

Ключевая проверка здесь - что приложение не обходит constraint trigger
БД: снимок весов, который сохраняет приложение, должен давать сумму 1.

Веса собственные часы целей считают на сервере: клиент не задаёт их,
они же используются отчётом (см. миграцию 0012).
"""
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import engine
from main import app

client = TestClient(app)


def _make_projects(count: int = 3) -> list[int]:
    suffix = uuid4().hex[:8]
    ids: list[int] = []
    with engine.begin() as conn:
        for i in range(count):
            ids.append(
                conn.execute(
                    text(
                        "INSERT INTO projects (name) VALUES (:name) RETURNING id"
                    ),
                    {"name": f"test_alloc_{suffix}_{i}"},
                ).scalar_one()
            )
    return ids


def test_set_general_then_rules_and_read_back():
    general, target_a, target_b = _make_projects()

    r = client.post(f"/projects/{general}/general", json={"is_general": True})
    assert r.status_code == 200
    assert r.json()["is_general"] is True

    r = client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": target_a, "weight_coefficient": "0.6"},
                {"target_project_id": target_b, "weight_coefficient": "0.4"},
            ],
        },
    )
    assert r.status_code == 201
    assert sorted(rule["target_project_id"] for rule in r.json()) == sorted(
        [target_a, target_b]
    )

    # Веса без часов у целей считаются равными долями: клиент не задаёт их.
    r = client.get("/allocation-rules", params={"general_project_id": general})
    assert r.status_code == 200
    assert len(r.json()) == 2
    weights = {rule["target_project_id"]: rule["weight_coefficient"] for rule in r.json()}
    assert weights == {target_a: "0.500000", target_b: "0.500000"}


def test_rules_on_non_general_project_conflict():
    general, target, _ = _make_projects()

    # Флаг ещё не выставлен - набор правил не имеет смысла
    r = client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": target, "weight_coefficient": "1.0"},
            ],
        },
    )
    assert r.status_code == 409


def test_weights_are_computed_not_sent():
    """С 0012 веса не приходят от клиента: считаются из собственных часов."""
    general, target_a, target_b = _make_projects()
    client.post(f"/projects/{general}/general", json={"is_general": True})

    r = client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": target_a, "weight_coefficient": "0.6"},
                {"target_project_id": target_b, "weight_coefficient": "0.4"},
            ],
        },
    )
    assert r.status_code == 201

    r = client.get("/allocation-rules", params={"general_project_id": general})
    assert r.status_code == 200
    weights = {rule["target_project_id"]: rule["weight_coefficient"] for rule in r.json()}
    # Часов ни у целей, ни у пула нет: равные доли.
    assert weights == {target_a: "0.500000", target_b: "0.500000"}


def test_repeat_post_replaces_previous_set():
    general, target_a, target_b = _make_projects()
    client.post(f"/projects/{general}/general", json={"is_general": True})

    client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": target_a, "weight_coefficient": "1.0"},
            ],
        },
    )
    client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": target_a, "weight_coefficient": "0.25"},
                {"target_project_id": target_b, "weight_coefficient": "0.75"},
            ],
        },
    )

    r = client.get("/allocation-rules", params={"general_project_id": general})
    weights = {rule["target_project_id"]: rule["weight_coefficient"] for rule in r.json()}
    # Веса без часов — равные, от клиентских «0.25/0.75» снимок не хранится.
    assert weights == {target_a: "0.500000", target_b: "0.500000"}


def test_self_allocation_is_rejected():
    general, _, _ = _make_projects()
    client.post(f"/projects/{general}/general", json={"is_general": True})

    # no_self_allocation (CHECK в БД) должен остановить набор
    r = client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": general, "weight_coefficient": "1.0"},
            ],
        },
    )
    assert r.status_code == 409


def test_delete_one_rule_breaks_sum_and_is_conflict():
    general, target_a, target_b = _make_projects()
    client.post(f"/projects/{general}/general", json={"is_general": True})
    posted = client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": target_a, "weight_coefficient": "0.5"},
                {"target_project_id": target_b, "weight_coefficient": "0.5"},
            ],
        },
    ).json()

    r = client.delete(f"/allocation-rules/{posted[0]['id']}")
    assert r.status_code == 409

    # Набор остался целым
    left = client.get("/allocation-rules", params={"general_project_id": general}).json()
    assert len(left) == 2


def test_unknown_target_project_is_404():
    general, _, _ = _make_projects()
    client.post(f"/projects/{general}/general", json={"is_general": True})

    r = client.post(
        "/allocation-rules",
        json={
            "general_project_id": general,
            "rules": [
                {"target_project_id": 987_654_321, "weight_coefficient": "1.0"},
            ],
        },
    )
    assert r.status_code == 404
