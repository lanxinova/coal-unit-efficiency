"""AI 燃烧优化建议：基于最新工况 + 历史样本寻优。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..algorithms.combustion_optimizer import CombustionOptimizer
from ..config import settings
from ..database import get_db
from ..deps import get_current_user, require_roles
from ..models.analysis import OptimizationSuggestion
from ..models.operation import EfficiencyRecord, OperatingSnapshot
from ..models.optimization_outcome import OptimizationOutcome
from ..models.unit import CoalUnit
from ..models.user import Role, User
from ..schemas import OptimizationOut, OptimizationStatusUpdate, OptimizeRequest
from ..services import efficiency_engine
from ..services.codes import next_code
from ..services.optimization_evidence import attach_input_evidence
from ..services.outcome_feedback import (
    OutcomeVerifyRequest,
    evaluate_execution_outcome,
    now_utc_iso,
    serialize_outcome,
    summarize_policy_feedback,
)

router = APIRouter(prefix="/optimization", tags=["AI燃烧优化"])
_eng = require_roles(Role.ENERGY_ENG)


def _history_samples(db: Session, unit_id: int, before: datetime, limit: int = 500) -> list[dict]:
    # 同一快照可重复计算；训练只取每个快照最新的一份结果。
    latest = db.query(func.max(EfficiencyRecord.id).label('id')).filter(
        EfficiencyRecord.unit_id == unit_id).group_by(EfficiencyRecord.snapshot_id).subquery()
    rows = (
        db.query(EfficiencyRecord, OperatingSnapshot)
        .join(OperatingSnapshot, EfficiencyRecord.snapshot_id == OperatingSnapshot.id)
        .join(latest, EfficiencyRecord.id == latest.c.id)
        .filter(EfficiencyRecord.unit_id == unit_id, OperatingSnapshot.unit_id == unit_id,
                OperatingSnapshot.ts < before)
        .order_by(OperatingSnapshot.ts.desc(), OperatingSnapshot.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "snapshot_id": s.id,
            "ts": s.ts.isoformat(),
            "load_mw": s.load_mw,
            "flue_o2": s.flue_o2,
            "flue_gas_temp": s.flue_gas_temp,
            "fly_ash_carbon": s.fly_ash_carbon,
            "net_coal_rate": r.net_coal_rate,
        }
        for r, s in reversed(rows)
    ]


@router.get("", response_model=list[OptimizationOut])
def list_suggestions(
    unit_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[OptimizationSuggestion]:
    q = db.query(OptimizationSuggestion)
    if unit_id is not None:
        q = q.filter(OptimizationSuggestion.unit_id == unit_id)
    return q.order_by(OptimizationSuggestion.ts.desc()).limit(min(limit, 500)).all()


@router.post("/generate", response_model=OptimizationOut, status_code=status.HTTP_201_CREATED)
def generate(payload: OptimizeRequest, db: Session = Depends(get_db), _: User = Depends(_eng)) -> OptimizationSuggestion:
    unit = db.get(CoalUnit, payload.unit_id)
    if unit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="机组不存在")
    snap = efficiency_engine.latest_snapshot(db, unit.id)
    if snap is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="该机组暂无工况数据")

    optimizer = CombustionOptimizer()
    samples = []
    if payload.use_history:
        samples = _history_samples(db, unit.id, snap.ts)
        optimizer.fit(samples)
    else:
        optimizer.evaluation['reason'] = 'HISTORY_DISABLED'
    try:
        result = optimizer.recommend(load_mw=snap.load_mw, capacity_mw=unit.capacity_mw,
            current_o2=snap.flue_o2, current_flue_temp=snap.flue_gas_temp,
            current_fly_ash_carbon=snap.fly_ash_carbon)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    attach_input_evidence(result, optimizer, unit, snap, settings.standard_coal_price)
    result.evaluation.update(snapshot_id=snap.id, snapshot_ts=snap.ts.isoformat(),
        history_snapshot_ids=[s['snapshot_id'] for s in samples],
        history_start=samples[0]['ts'] if samples else None,
        history_end=samples[-1]['ts'] if samples else None)

    # 折算日省金额：日发电量 × 煤耗降幅 → 节标煤 → 金额
    gen_kwh_day = snap.load_mw * 24.0 * 1000.0
    saving_t_day = result.predicted_coal_rate_drop * gen_kwh_day / 1_000_000.0
    saving_yuan_day = round(saving_t_day * settings.standard_coal_price, 2)

    suggestion = OptimizationSuggestion(
        unit_id=unit.id,
        code=next_code(db, OptimizationSuggestion, OptimizationSuggestion.code, "OPT"),
        ts=datetime.now(timezone.utc),
        load_mw=snap.load_mw,
        coal_lhv=snap.coal_lhv,
        current_o2=snap.flue_o2,
        recommended_o2=result.recommended_o2,
        current_flue_temp=snap.flue_gas_temp,
        current_fly_ash_carbon=snap.fly_ash_carbon,
        recommended_secondary_air=result.secondary_air,
        recommended_mill_combo=result.mill_combo,
        predicted_coal_rate_drop=result.predicted_coal_rate_drop,
        predicted_saving_yuan_day=saving_yuan_day,
        confidence=result.confidence,
        model_version=result.model_version,
        rationale=result.rationale,
        evaluation=result.evaluation,
        status="PENDING",
    )
    db.add(suggestion)
    db.commit()
    db.refresh(suggestion)
    return suggestion


@router.patch("/{sugg_id}", response_model=OptimizationOut)
def update_status(
    sugg_id: int,
    payload: OptimizationStatusUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(_eng),
) -> OptimizationSuggestion:
    row = db.get(OptimizationSuggestion, sugg_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="建议不存在")
    row.status = payload.status
    db.commit()
    db.refresh(row)
    return row


def _resolve_efficiency(db: Session, unit: CoalUnit, snap: OperatingSnapshot) -> EfficiencyRecord:
    rec = (
        db.query(EfficiencyRecord)
        .filter(EfficiencyRecord.snapshot_id == snap.id)
        .order_by(EfficiencyRecord.id.desc())
        .first()
    )
    if rec is not None:
        return rec
    return efficiency_engine.compute_record(unit, snap)


@router.get("/feedback-summary")
def get_feedback_summary(
    unit_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    """按预测与实测分离口径汇总已验证执行效果，输出策略偏差反馈与失败复盘清单。"""
    q = db.query(OptimizationOutcome)
    if unit_id is not None:
        q = q.filter(OptimizationOutcome.unit_id == unit_id)
    rows = q.order_by(OptimizationOutcome.id.desc()).all()
    sugg_ids = [r.suggestion_id for r in rows]
    codes = {}
    if sugg_ids:
        codes = {
            s.id: s.code
            for s in db.query(OptimizationSuggestion.id, OptimizationSuggestion.code)
            .filter(OptimizationSuggestion.id.in_(sugg_ids))
            .all()
        }
    return summarize_policy_feedback(rows, codes)


@router.get("/{sugg_id}/outcome")
def read_suggestion_outcome(
    sugg_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    sugg = db.get(OptimizationSuggestion, sugg_id)
    if sugg is None:
        raise HTTPException(status_code=404, detail="建议不存在")
    row = db.query(OptimizationOutcome).filter_by(suggestion_id=sugg_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="该建议尚未登记执行效果验证")
    return serialize_outcome(row, sugg.code)


@router.post("/{sugg_id}/verify-outcome", status_code=status.HTTP_201_CREATED)
def verify_suggestion_outcome(
    sugg_id: int,
    payload: OutcomeVerifyRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    """登记已采纳燃烧建议的实际执行动作与前后工况快照，控制负荷/煤质干扰并分别输出预测与实测收益。"""
    sugg = db.get(OptimizationSuggestion, sugg_id)
    if sugg is None:
        raise HTTPException(status_code=404, detail="建议不存在")

    req_id_str = str(payload.request_id)
    existing_req = db.query(OptimizationOutcome).filter_by(request_id=req_id_str).first()
    if existing_req is not None:
        if (
            existing_req.suggestion_id != sugg_id
            or existing_req.baseline_snapshot_id != payload.baseline_snapshot_id
            or existing_req.post_snapshot_id != payload.post_snapshot_id
            or existing_req.executed_action != payload.executed_action
            or existing_req.created_by != user.username
        ):
            raise HTTPException(status_code=409, detail="请求编号已用于不同的执行效果验证")
        response.status_code = 200
        return serialize_outcome(existing_req, sugg.code)

    if sugg.status != "ADOPTED":
        raise HTTPException(status_code=409, detail="仅已采纳（ADOPTED）的优化建议可登记执行效果验证")

    if db.query(OptimizationOutcome).filter_by(suggestion_id=sugg_id).first() is not None:
        raise HTTPException(status_code=409, detail="该优化建议已完成执行效果验证，禁止重复归因")

    unit = db.get(CoalUnit, sugg.unit_id)
    base_snap = db.get(OperatingSnapshot, payload.baseline_snapshot_id)
    post_snap = db.get(OperatingSnapshot, payload.post_snapshot_id)
    if unit is None or base_snap is None or post_snap is None:
        raise HTTPException(status_code=404, detail="机组或前后对照工况快照不存在")
    if base_snap.unit_id != sugg.unit_id or post_snap.unit_id != sugg.unit_id:
        raise HTTPException(status_code=409, detail="对照工况快照必须属于该优化建议对应机组")
    if post_snap.ts <= base_snap.ts:
        raise HTTPException(status_code=422, detail="执行后工况快照时间必须晚于执行前基准快照")

    base_eff = _resolve_efficiency(db, unit, base_snap)
    post_eff = _resolve_efficiency(db, unit, post_snap)
    computed = evaluate_execution_outcome(
        suggestion=sugg,
        base_snap=base_snap,
        base_eff=base_eff,
        post_snap=post_snap,
        post_eff=post_eff,
        req=payload,
        standard_coal_price=settings.standard_coal_price,
    )

    row = OptimizationOutcome(
        request_id=req_id_str,
        suggestion_id=sugg.id,
        unit_id=sugg.unit_id,
        baseline_snapshot_id=base_snap.id,
        post_snapshot_id=post_snap.id,
        executed_action=payload.executed_action,
        executed_at=payload.executed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        review_notes=payload.review_notes,
        created_by=user.username,
        created_at=now_utc_iso(),
        **computed,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing_req = db.query(OptimizationOutcome).filter_by(request_id=req_id_str).first()
        if existing_req is not None and existing_req.suggestion_id == sugg_id:
            response.status_code = 200
            return serialize_outcome(existing_req, sugg.code)
        raise HTTPException(status_code=409, detail="执行效果验证写入冲突") from exc
    db.refresh(row)
    return serialize_outcome(row, sugg.code)
