"""电价、负荷、检修窗口与燃料成本协同模拟决策 API。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models.unit import CoalUnit
from ..models.user import User
from ..services.economic_dispatch import EconomicScenarioCompareRequest, compare_economic_scenarios

router = APIRouter(prefix="/dispatch", tags=["经营协同情景决策"])


@router.post("/scenarios/compare")
def compare_dispatch_scenarios(
    payload: EconomicScenarioCompareRequest,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    unit = db.query(CoalUnit).filter(CoalUnit.code == payload.unit_code, CoalUnit.is_active.is_(True)).first()
    if unit is None:
        raise HTTPException(status_code=404, detail="运行机组不存在")
    if payload.constraints.min_stable_load_mw > unit.capacity_mw:
        raise HTTPException(status_code=422, detail="最小稳燃出力不能超过机组额定容量")
    return compare_economic_scenarios(
        unit_code=unit.code,
        capacity_mw=unit.capacity_mw,
        design_net_coal_rate=unit.design_net_coal_rate,
        design_aux_ratio=unit.design_aux_ratio,
        req=payload,
    )
