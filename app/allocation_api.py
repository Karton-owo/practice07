"""HTTP-слой правил аллокации общих проектов (ТЗ 2.4).

Правила задаются НАБОРОМ на общий проект: при сохранении старый набор
удаляется и вставляется новый в одной транзакции. Так удобнее, чем
править по одной строке: constraint trigger `trg_allocation_weights_sum`
проверяет сумму весов = 1 в конце транзакции (DEFERRABLE), поэтому
промежуточные состояния не считаются ошибкой.

С 0012 вес НЕ задаётся клиентом: он вычисляется из собственных часов целей
(`v_allocation_weights`). В `allocation_rules.weight_coefficient` хранится
снимок вычисленного веса на момент сохранения — он нужен триггеру БД и
чтению набора, но отчёт всегда пересчитывает вес по актуальным часам.
"""
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models
from app.database import get_db
from app.schemas import (
    AllocationRuleOut,
    AllocationRulesSet,
    ProjectGeneralFlag,
    ProjectOut,
)

router = APIRouter()

WEIGHT_QUANT = Decimal("0.000001")


def _computed_weights(db: Session, target_ids: list[int]) -> dict[int, Decimal]:
    """Снимок весов для сохранения: доля собственных часов цели в группе.

    Отчёт использует не этот снимок, а `v_allocation_weights`: тот считает
    веса по актуальным данным. Здесь важно получить неотрицательный набор,
    сумма которого ровно 1, — иначе его не пропустит constraint trigger.
    """
    if not target_ids:
        return {}

    rows = db.execute(
        text(
            """
            SELECT project_id, COALESCE(sum(hours_spent), 0) AS own_hours
            FROM v_fact_cost
            WHERE project_id = ANY(:ids)
            GROUP BY project_id
            """
        ),
        {"ids": target_ids},
    ).all()
    own = {row.project_id: Decimal(row.own_hours) for row in rows}
    total = sum((own.get(pid, Decimal("0")) for pid in target_ids), Decimal("0"))

    # Нулевые цели идут первыми и сохраняют вес 0; остаток округления
    # достаётся самой крупной цели. Если часов нет ни у кого — доли равные.
    ordered = sorted(target_ids, key=lambda pid: (own.get(pid, Decimal("0")), pid))
    weights: dict[int, Decimal] = {}
    used = Decimal("0")
    count = len(ordered)
    for index, pid in enumerate(ordered):
        if index == count - 1:
            weight = Decimal("1") - used
        elif total > 0:
            weight = (own.get(pid, Decimal("0")) / total).quantize(
                WEIGHT_QUANT, rounding=ROUND_HALF_UP
            )
        else:
            weight = (Decimal("1") / count).quantize(
                WEIGHT_QUANT, rounding=ROUND_HALF_UP
            )
        weights[pid] = max(weight, Decimal("0"))
        used += weights[pid]
    return weights


@router.post("/projects/{project_id}/general", response_model=ProjectOut)
def set_general(project_id: int, payload: ProjectGeneralFlag, db: Session = Depends(get_db)):
    """Пометить проект общим (или снять пометку). Правила аллокации - ниже."""
    project = db.get(models.Project, project_id)
    if project is None:
        raise HTTPException(404, "Проект не найден")

    project.is_general = payload.is_general
    try:
        db.commit()
    except IntegrityError as exc:
        # Например, попытка снять флаг у проекта, на который уже размазаны часы
        db.rollback()
        raise HTTPException(409, f"Не удалось изменить флаг: {exc.orig}")
    db.refresh(project)
    return project


@router.get("/allocation-rules", response_model=list[AllocationRuleOut])
def list_rules(
    general_project_id: int | None = Query(None, description="Только правила этого общего проекта"),
    db: Session = Depends(get_db),
):
    query = db.query(models.AllocationRule)
    if general_project_id is not None:
        query = query.filter(
            models.AllocationRule.general_project_id == general_project_id
        )
    return query.order_by(
        models.AllocationRule.general_project_id,
        models.AllocationRule.target_project_id,
    ).all()


@router.post("/allocation-rules", response_model=list[AllocationRuleOut], status_code=201)
def replace_rules(payload: AllocationRulesSet, db: Session = Depends(get_db)):
    """
    Полная замена набора целей общего проекта.

    Вес каждой цели считается из её собственных часов, а не берётся из
    payload. Сумма весов всегда 1 (это же проверяет триггер БД на COMMIT).
    Дубли целевых проектов и аллокация проекта на себя отсекаются
    ограничениями.
    """
    general = db.get(models.Project, payload.general_project_id)
    if general is None:
        raise HTTPException(404, "Общий проект не найден")
    if not general.is_general:
        raise HTTPException(
            409,
            "Проект не помечен общим: сначала POST /projects/{id}/general",
        )

    targets = [rule.target_project_id for rule in payload.rules]
    if len(targets) != len(set(targets)):
        raise HTTPException(422, "Целевые проекты в наборе повторяются")

    existing = {
        p.id for p in db.query(models.Project.id).filter(models.Project.id.in_(targets))
    }
    missing = [t for t in targets if t not in existing]
    if missing:
        raise HTTPException(404, f"Целевые проекты не найдены: {missing}")

    weights = _computed_weights(db, targets)

    db.query(models.AllocationRule).filter(
        models.AllocationRule.general_project_id == payload.general_project_id
    ).delete(synchronize_session=False)

    for rule in payload.rules:
        db.add(
            models.AllocationRule(
                general_project_id=payload.general_project_id,
                target_project_id=rule.target_project_id,
                weight_coefficient=weights[rule.target_project_id],
            )
        )

    try:
        # COMMIT здесь - момент проверки DEFERRABLE-триггера суммы весов
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            409,
            "Набор правил отклонён БД: сумма весов должна быть 1, "
            "проект не может аллоцироваться на себя. " + str(exc.orig),
        )

    return (
        db.query(models.AllocationRule)
        .filter(models.AllocationRule.general_project_id == payload.general_project_id)
        .order_by(models.AllocationRule.target_project_id)
        .all()
    )


@router.delete("/allocation-rules/{rule_id}", status_code=204)
def delete_rule(rule_id: int, db: Session = Depends(get_db)):
    """Удалить одно правило. Сумма весов перестанет быть 1 - триггер остановит."""
    rule = db.get(models.AllocationRule, rule_id)
    if rule is None:
        raise HTTPException(404, "Правило не найдено")

    db.delete(rule)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            409,
            "Удаление нарушит сумму весов = 1; правьте набором через POST /allocation-rules. "
            + str(exc.orig),
        )
    return None
