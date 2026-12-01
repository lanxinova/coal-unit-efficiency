"""跨系统集成入库端点（共享密钥鉴权）。

← 煤质化验系统推送各机组入炉煤最新低位发热量，缓存供工况录入时回填默认值。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from uuid import UUID
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user, require_roles
from ..models.user import Role, User
from ..models.unit import CoalUnit
from ..models.coal_association import CoalScenarioAllocation
from ..models.operation import OperatingSnapshot
from ..services.efficiency_engine import compute_record
from ..services.coal_quality_adapter import (CoalQualityPreview, Conditions, ContractModel, Identity,
                                             Measurement, SafeAwareDatetime, adapt, utc_text)
from pydantic import BaseModel, BeforeValidator, Field, ValidationError, field_validator, model_validator

from ..config import settings

router = APIRouter(prefix="/integration", tags=["跨系统集成"])

# unit_code -> 最新入炉煤低位发热量 kJ/kg
_fuel_cache: dict[str, float] = {}


class CoalLhvPush(BaseModel):
    unit_code: str
    coal_lhv: float


def _verify(secret: str | None) -> None:
    if secret != settings.integration_secret:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="集成密钥无效")


@router.get("/health")
def health() -> dict:
    return {"service": "coal-unit-efficiency", "status": "ok", "cached_units": len(_fuel_cache)}


@router.post("/coal-lhv")
def receive_coal_lhv(
    payload: CoalLhvPush, x_integration_secret: str | None = Header(default=None)
) -> dict:
    _verify(x_integration_secret)
    _fuel_cache[payload.unit_code] = payload.coal_lhv
    return {"ok": True, "unit_code": payload.unit_code, "coal_lhv": payload.coal_lhv}


@router.get("/coal-lhv/{unit_code}")
def get_cached_lhv(unit_code: str) -> dict:
    return {"unit_code": unit_code, "coal_lhv": _fuel_cache.get(unit_code)}


@router.post('/coal-quality-preview')
def preview_coal_quality(
    payload: CoalQualityPreview,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    """用户指定批次的情景估算，保留来源；不自动认定为实际入炉煤。"""
    unit = db.query(CoalUnit).filter(CoalUnit.code == payload.allocation.unit_code).first()
    if unit is None:
        raise HTTPException(status_code=404, detail='关联机组不存在')
    if payload.conditions.load_mw > unit.capacity_mw:
        raise HTTPException(status_code=422, detail='情景负荷超过机组额定容量')
    heat, lineage = adapt(payload)
    data = payload.conditions.model_dump()
    data['ts'] = data['ts'].astimezone(timezone.utc)
    snapshot = OperatingSnapshot(unit_id=unit.id, coal_lhv=heat, **data)
    record = compute_record(unit, snapshot)
    efficiency = {column.name: getattr(record, column.name) for column in record.__table__.columns
                  if column.name not in {'id', 'unit_id', 'snapshot_id', 'ts', 'created_at'}}
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in efficiency.values()):
        raise HTTPException(status_code=422, detail='当前工况或机组参数无法形成有限计算结果')
    return {'mode': 'scenario_preview', 'unit_code': unit.code, 'coal_lhv_kj_kg': heat,
            'lineage': lineage, 'efficiency': efficiency}


def sanitize_nonfinite(value):
    # 保证无效输入的422详情可以编码，且不把无穷数字当成有效声明。
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, str) and any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        return None
    if isinstance(value, list):
        return [sanitize_nonfinite(item) for item in value]
    if isinstance(value, dict):
        return {(key if not any(0xD800 <= ord(char) <= 0xDFFF for char in key)
                 else '__invalid_unicode_key__'): sanitize_nonfinite(item)
                for key, item in value.items()}
    return value


class AllocationCreate(ContractModel):
    request_id: UUID
    source_instance: Identity
    batch_id: Identity
    unit_code: Annotated[Identity, Field(max_length=16)]
    valid_from: SafeAwareDatetime
    valid_to: SafeAwareDatetime
    evidence: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator('source_instance', 'batch_id', 'unit_code', 'evidence')
    @classmethod
    def storable_text(cls, value):
        if '\x00' in value:
            raise ValueError('文本不能包含零字符')
        if not value.strip():
            raise ValueError('文本不能为空')
        return value

    @model_validator(mode='after')
    def window(self):
        if self.valid_from >= self.valid_to:
            raise ValueError('关联结束时间必须晚于开始时间')
        return self


class SavedPreview(ContractModel):
    allocation_id: Annotated[int, Field(ge=1, le=9223372036854775807)]
    measurement: Measurement
    conditions: Conditions


def allocation_dict(row: CoalScenarioAllocation) -> dict:
    return {'id': row.id, 'kind': 'scenario', 'request_id': row.request_id,
            'source_instance': row.source_instance, 'batch_id': row.batch_id,
            'unit_code': row.unit_code, 'valid_from': row.valid_from, 'valid_to': row.valid_to,
            'evidence': row.evidence, 'created_by': row.created_by, 'created_at': row.created_at}


def same_request(row: CoalScenarioAllocation, data: dict) -> bool:
    return all(getattr(row, key) == value for key, value in data.items())


@router.post('/coal-quality-allocations', status_code=201)
def create_coal_allocation(
    payload: Annotated[AllocationCreate, BeforeValidator(sanitize_nonfinite)], response: Response, db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    data = {'request_id': str(payload.request_id), 'source_instance': payload.source_instance,
            'batch_id': payload.batch_id, 'unit_code': payload.unit_code,
            'valid_from': utc_text(payload.valid_from), 'valid_to': utc_text(payload.valid_to),
            'evidence': payload.evidence, 'created_by': user.username}
    existing = db.query(CoalScenarioAllocation).filter_by(request_id=data['request_id']).first()
    if existing:
        if not same_request(existing, data):
            raise HTTPException(status_code=409, detail='请求标识已用于不同的情景声明')
        response.status_code = 200
        return allocation_dict(existing)
    if not db.query(CoalUnit).filter_by(code=payload.unit_code).first():
        raise HTTPException(status_code=404, detail='关联机组不存在')
    row = CoalScenarioAllocation(**data, created_at=utc_text(datetime.now(timezone.utc)))
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = db.query(CoalScenarioAllocation).filter_by(request_id=data['request_id']).first()
        if existing and same_request(existing, data):
            response.status_code = 200
            return allocation_dict(existing)
        raise HTTPException(status_code=409, detail='情景声明请求冲突') from exc
    db.refresh(row)
    return allocation_dict(row)


@router.get('/coal-quality-allocations')
def list_coal_allocations(
    source_instance: Annotated[Identity, BeforeValidator(sanitize_nonfinite), Query()],
    batch_id: Annotated[Identity, BeforeValidator(sanitize_nonfinite), Query()],
    before_id: Annotated[int | None, Query(ge=1, le=9223372036854775807)] = None,
    db: Session = Depends(get_db), _: User = Depends(get_current_user),
) -> dict:
    if '\x00' in source_instance or '\x00' in batch_id:
        raise HTTPException(status_code=422, detail='来源标识不能包含零字符')
    query = db.query(CoalScenarioAllocation).filter_by(source_instance=source_instance, batch_id=batch_id)
    if before_id is not None:
        query = query.filter(CoalScenarioAllocation.id < before_id)
    rows = query.order_by(CoalScenarioAllocation.id.desc()).limit(101).all()
    truncated = len(rows) > 100
    return {'items': [allocation_dict(row) for row in rows[:100]], 'truncated': truncated,
            'next_before_id': rows[99].id if truncated else None}


@router.get('/coal-quality-allocations/{allocation_id}')
def read_coal_allocation(
    allocation_id: Annotated[int, Path(ge=1, le=9223372036854775807)],
    db: Session = Depends(get_db), _: User = Depends(get_current_user),
) -> dict:
    row = db.get(CoalScenarioAllocation, allocation_id)
    if row is None:
        raise HTTPException(status_code=404, detail='情景关联不存在')
    return allocation_dict(row)


@router.post('/coal-quality-preview/saved')
def preview_saved_allocation(
    payload: Annotated[SavedPreview, BeforeValidator(sanitize_nonfinite)], db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    row = db.get(CoalScenarioAllocation, payload.allocation_id)
    if row is None:
        raise HTTPException(status_code=404, detail='情景关联不存在')
    try:
        combined = CoalQualityPreview.model_validate({
            'contract_version': 'coal-quality-energy/v1', 'measurement': payload.measurement,
            'allocation': {'source_instance': row.source_instance, 'batch_id': row.batch_id,
                           'unit_code': row.unit_code, 'valid_from': row.valid_from, 'valid_to': row.valid_to},
            'conditions': payload.conditions,
        })
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail='情景关联与测量或工况不一致') from exc
    result = preview_coal_quality(combined, db=db, _=user)
    result['association_id'] = row.id
    return result


from ..models.coal_measurement import CoalMeasurementEvidence
from ..services.coal_time_evidence import MeasurementCreate, evidence_dict


@router.post('/coal-quality-measurements', status_code=201)
def save_measurement(
    payload: Annotated[MeasurementCreate, BeforeValidator(sanitize_nonfinite)], response: Response,
    db: Session = Depends(get_db), user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    content, digest = payload.content()
    data = {'request_id': str(payload.request_id), 'content_json': content,
            'content_sha256': digest, 'created_by': user.username}
    existing = db.query(CoalMeasurementEvidence).filter_by(request_id=data['request_id']).first()
    if existing:
        if not same_request(existing, data):
            raise HTTPException(status_code=409, detail='请求标识已用于不同测量声明')
        response.status_code = 200
        return evidence_dict(existing)
    row = CoalMeasurementEvidence(**data, created_at=utc_text(datetime.now(timezone.utc)))
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = db.query(CoalMeasurementEvidence).filter_by(request_id=data['request_id']).first()
        if existing and same_request(existing, data):
            response.status_code = 200
            return evidence_dict(existing)
        raise HTTPException(status_code=409, detail='测量声明请求冲突') from exc
    db.refresh(row)
    return evidence_dict(row)


@router.get('/coal-quality-measurements/{measurement_id}')
def read_measurement(
    measurement_id: Annotated[int, Path(ge=1, le=9223372036854775807)],
    db: Session = Depends(get_db), _: User = Depends(get_current_user),
) -> dict:
    row = db.get(CoalMeasurementEvidence, measurement_id)
    if row is None:
        raise HTTPException(status_code=404, detail='测量依据不存在')
    return evidence_dict(row)


class EvidencedPreview(ContractModel):
    measurement_id: Annotated[int, Field(ge=1, le=9223372036854775807)]
    allocation_id: Annotated[int, Field(ge=1, le=9223372036854775807)]
    conditions: Conditions


@router.post('/coal-quality-preview/evidenced')
def preview_evidenced(
    payload: Annotated[EvidencedPreview, BeforeValidator(sanitize_nonfinite)],
    db: Session = Depends(get_db), user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    saved = read_measurement(payload.measurement_id, db=db, _=user)
    result = preview_saved_allocation(SavedPreview(allocation_id=payload.allocation_id,
                                      measurement=saved['measurement'], conditions=payload.conditions), db=db, user=user)
    result['measurement_evidence'] = saved
    return result


from ..algorithms.combustion_optimizer import _mill_combo, optimal_o2_for_load
from ..models.yard_consumption import YardConsumptionEvidence
from ..services.yard_consumption_lineage import (
    StockoutPreviewRequest,
    YardConsumptionEvidenceCreate,
    compute_weighted_stockout_lhv,
    consumption_evidence_dict,
)


@router.post('/yard-consumption-evidences', status_code=201)
def save_yard_consumption_evidence(
    payload: Annotated[YardConsumptionEvidenceCreate, BeforeValidator(sanitize_nonfinite)],
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    """保存经摘要核验的煤场出场 FIFO 账面依据与上仓供煤窗口声明，保留非炉前直测边界。"""
    encoded, record_digest = payload.serialize_for_storage()
    acc = payload.yard_accounting
    mapping = payload.unit_mapping
    data = {
        'request_id': str(payload.request_id),
        'source_instance': acc.source_instance,
        'stockout_id': acc.stockout_id,
        'stockout_no': acc.stockout_no,
        'unit_code': mapping.unit_code,
        'valid_from': utc_text(mapping.bunker_window_from),
        'valid_to': utc_text(mapping.bunker_window_to),
        'accounting_sha256': acc.content_sha256,
        'content_json': encoded,
        'record_sha256': record_digest,
        'created_by': user.username,
    }
    existing = db.query(YardConsumptionEvidence).filter_by(request_id=data['request_id']).first()
    if existing:
        if not same_request(existing, data):
            raise HTTPException(status_code=409, detail='请求标识已用于不同的出场消耗依据声明')
        response.status_code = 200
        return consumption_evidence_dict(existing)

    if not db.query(CoalUnit).filter_by(code=mapping.unit_code).first():
        raise HTTPException(status_code=404, detail='关联机组不存在')

    conflicting_stockout = (
        db.query(YardConsumptionEvidence)
        .filter_by(source_instance=acc.source_instance, stockout_id=acc.stockout_id)
        .first()
    )
    if conflicting_stockout and conflicting_stockout.accounting_sha256 != acc.content_sha256:
        raise HTTPException(status_code=409, detail='同一来源出场单已登记不同摘要的账面依据')

    row = YardConsumptionEvidence(**data, created_at=utc_text(datetime.now(timezone.utc)))
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = db.query(YardConsumptionEvidence).filter_by(request_id=data['request_id']).first()
        if existing and same_request(existing, data):
            response.status_code = 200
            return consumption_evidence_dict(existing)
        raise HTTPException(status_code=409, detail='出场消耗依据声明请求冲突') from exc
    db.refresh(row)
    return consumption_evidence_dict(row)


@router.get('/yard-consumption-evidences')
def list_yard_consumption_evidences(
    unit_code: Annotated[str | None, Query(max_length=16)] = None,
    source_instance: Annotated[str | None, Query(max_length=128)] = None,
    stockout_no: Annotated[str | None, Query(max_length=64)] = None,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    q = db.query(YardConsumptionEvidence)
    if unit_code is not None:
        q = q.filter_by(unit_code=unit_code)
    if source_instance is not None:
        q = q.filter_by(source_instance=source_instance)
    if stockout_no is not None:
        q = q.filter_by(stockout_no=stockout_no)
    rows = q.order_by(YardConsumptionEvidence.id.desc()).limit(100).all()
    return {'items': [consumption_evidence_dict(r) for r in rows]}


@router.get('/yard-consumption-evidences/{evidence_id}')
def read_yard_consumption_evidence(
    evidence_id: Annotated[int, Path(ge=1, le=9223372036854775807)],
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    row = db.get(YardConsumptionEvidence, evidence_id)
    if row is None:
        raise HTTPException(status_code=404, detail='出场消耗依据不存在')
    return consumption_evidence_dict(row)


@router.post('/coal-quality-preview/from-stockout')
def preview_from_yard_stockout(
    payload: Annotated[StockoutPreviewRequest, BeforeValidator(sanitize_nonfinite)],
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.OPERATOR, Role.ENERGY_ENG)),
) -> dict:
    """按已核验煤场出场单 FIFO 权重与入厂化验依据自动折算加权入炉热值并预览机组能效。"""
    stored_cons = read_yard_consumption_evidence(payload.consumption_evidence_id, db=db, _=user)
    unit_code = stored_cons['unit_mapping']['unit_code']
    unit = db.query(CoalUnit).filter(CoalUnit.code == unit_code).first()
    if unit is None:
        raise HTTPException(status_code=404, detail='关联机组不存在')
    if payload.conditions.load_mw > unit.capacity_mw:
        raise HTTPException(status_code=422, detail='情景负荷超过机组额定容量')

    meas_ids = {lk.measurement_evidence_id for lk in payload.batch_measurements}
    meas_rows = db.query(CoalMeasurementEvidence).filter(CoalMeasurementEvidence.id.in_(meas_ids)).all()
    meas_by_id = {r.id: evidence_dict(r) for r in meas_rows}
    missing_meas = sorted(meas_ids - set(meas_by_id))
    if missing_meas:
        raise HTTPException(status_code=404, detail=f'测量依据不存在: {missing_meas[0]}')

    try:
        weighted_lhv, lineage = compute_weighted_stockout_lhv(
            stored_cons, payload.batch_measurements, meas_by_id, payload.conditions
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    cond_data = payload.conditions.model_dump()
    cond_data['ts'] = cond_data['ts'].astimezone(timezone.utc)
    snapshot = OperatingSnapshot(unit_id=unit.id, coal_lhv=weighted_lhv, **cond_data)
    record = compute_record(unit, snapshot)
    efficiency = {
        column.name: getattr(record, column.name)
        for column in record.__table__.columns
        if column.name not in {'id', 'unit_id', 'snapshot_id', 'ts', 'created_at'}
    }
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in efficiency.values()):
        raise HTTPException(status_code=422, detail='当前工况或机组参数无法形成有限计算结果')

    return {
        'mode': 'yard_stockout_evidenced_preview',
        'consumption_scope': 'bunker_delivery_fifo_scenario',
        'is_direct_furnace_metering': False,
        'unit_code': unit.code,
        'coal_lhv_kj_kg': weighted_lhv,
        'consumption_lineage': lineage,
        'efficiency': efficiency,
    }


@router.get('/unit-combustion-window/{unit_code}')
def get_unit_combustion_window(
    unit_code: Annotated[str, Path(min_length=1, max_length=16)],
    load_mw: Annotated[float, Query(gt=0, le=2000)],
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    """只读输出机组在指定负荷下的建议氧量区间与稳燃干燥无灰基挥发分(Vdaf)下限，供配煤耦合校核。"""
    if not math.isfinite(load_mw):
        raise HTTPException(status_code=422, detail='负荷必须为有限正数')
    unit = db.query(CoalUnit).filter(CoalUnit.code == unit_code, CoalUnit.is_active.is_(True)).first()
    if unit is None:
        raise HTTPException(status_code=404, detail='运行机组不存在')
    if load_mw > unit.capacity_mw:
        raise HTTPException(status_code=422, detail='请求负荷超过机组额定容量')

    load_ratio = round(load_mw / unit.capacity_mw, 4)
    rec_o2 = optimal_o2_for_load(load_mw, unit.capacity_mw)
    if load_ratio < 0.50:
        regime = 'DEEP_PEAK_SHAVING'
        min_safe_vdaf_pct = 22.0
    elif load_ratio < 0.75:
        regime = 'PARTIAL_LOAD'
        min_safe_vdaf_pct = 18.0
    else:
        regime = 'HIGH_LOAD'
        min_safe_vdaf_pct = 15.0

    return {
        'contract_version': 'unit-combustion-window/v1',
        'source_system': 'coal-unit-efficiency',
        'unit_code': unit.code,
        'unit_name': unit.name,
        'capacity_mw': unit.capacity_mw,
        'load_mw': load_mw,
        'load_ratio': load_ratio,
        'load_regime': regime,
        'recommended_o2_pct': rec_o2,
        'o2_operating_band_pct': [
            round(max(1.8, rec_o2 - 0.6), 2),
            round(min(6.5, rec_o2 + 0.8), 2),
        ],
        'min_safe_vdaf_pct': min_safe_vdaf_pct,
        'recommended_mill_combo': _mill_combo(load_mw, unit.capacity_mw),
    }
