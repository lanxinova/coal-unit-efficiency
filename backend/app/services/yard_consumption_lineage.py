"""核验煤场 yard-accounting/v1 出场 FIFO 依据并计算多批次加权入炉情景热值。"""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator

from .coal_quality_adapter import Conditions, ContractModel, Identity, Measurement, SafeAwareDatetime, utc_text

MILLI = Decimal("0.001")


def _check_storable(text_value: str, label: str = "文本") -> str:
    if not isinstance(text_value, str) or not text_value.strip():
        raise ValueError(f"{label}不能为空")
    if "\x00" in text_value or any(0xD800 <= ord(c) <= 0xDFFF for c in text_value):
        raise ValueError(f"{label}包含不可存储字符")
    return text_value


def _parse_tonnes_str(value: str, *, allow_zero: bool = False) -> Decimal:
    _check_storable(value, "吨数字符串")
    try:
        num = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("吨数格式无效") from exc
    if not num.is_finite() or num < 0 or (not allow_zero and num == 0) or num > Decimal("1000000000000"):
        raise ValueError("吨数超出有效范围")
    if num % MILLI != 0 or value != f"{num:.3f}":
        raise ValueError("吨数须为标准三位小数千分吨字符串")
    return num


class YardTimeProvenance(ContractModel):
    kind: Literal["caller_declared_offset"]
    offset_minutes: Annotated[StrictInt, Field(ge=-840, le=840)]
    evidence: Annotated[str, Field(min_length=1, max_length=500)]
    declared_by: Identity
    stored_time: Annotated[str, Field(min_length=1, max_length=40)]

    @field_validator("evidence", "declared_by", "stored_time")
    @classmethod
    def check_text(cls, value: str) -> str:
        return _check_storable(value)


class YardFifoItem(ContractModel):
    stockin_id: Identity
    stockin_no: Identity
    stocked_at: SafeAwareDatetime
    quantity_tonnes: Annotated[str, Field(min_length=5, max_length=32)]
    remaining_after_tonnes: Annotated[str, Field(min_length=5, max_length=32)]

    @field_validator("stockin_id", "stockin_no")
    @classmethod
    def check_id_text(cls, value: str) -> str:
        return _check_storable(value)

    @model_validator(mode="after")
    def validate_quantities(self) -> "YardFifoItem":
        _parse_tonnes_str(self.quantity_tonnes, allow_zero=False)
        _parse_tonnes_str(self.remaining_after_tonnes, allow_zero=True)
        return self


class YardAccountingPayload(ContractModel):
    contract_version: Literal["yard-accounting/v1"]
    evidence_kind: Literal["inventory_fifo_accounting"]
    verification_scope: Literal["current_database_state_only"]
    historical_source_identity_verified: StrictBool
    source_system: Literal["coal-yard-management"]
    source_instance: Identity
    stockout_id: Identity
    stockout_no: Identity
    yard_id: Identity
    coal_type: Annotated[str, Field(min_length=1, max_length=50)]
    quantity_tonnes: Annotated[str, Field(min_length=5, max_length=32)]
    destination_text: Annotated[str, Field(min_length=1, max_length=100)]
    delivered_at: SafeAwareDatetime
    status: Literal["COMPLETED", "APPROVED"]
    fifo: Annotated[list[YardFifoItem], Field(min_length=1, max_length=100)]
    time_provenance: YardTimeProvenance
    content_sha256: Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]

    @field_validator("source_instance", "stockout_id", "stockout_no", "yard_id", "coal_type", "destination_text")
    @classmethod
    def check_fields(cls, value: str) -> str:
        return _check_storable(value)

    @model_validator(mode="after")
    def verify_accounting_integrity_and_sha256(self) -> "YardAccountingPayload":
        if self.historical_source_identity_verified is not False:
            raise ValueError("账面出场依据不得伪造历史物理来源认证标志")

        total_qty = _parse_tonnes_str(self.quantity_tonnes, allow_zero=False)
        seen_nos: set[str] = set()
        seen_ids: set[str] = set()
        fifo_sum = Decimal("0.000")
        for item in self.fifo:
            if item.stockin_no in seen_nos or item.stockin_id in seen_ids:
                raise ValueError("FIFO 明细存在重复入场批次引用")
            seen_nos.add(item.stockin_no)
            seen_ids.add(item.stockin_id)
            if item.stocked_at > self.delivered_at:
                raise ValueError("FIFO 入场时间不能晚于出场时间")
            fifo_sum += _parse_tonnes_str(item.quantity_tonnes, allow_zero=False)

        if fifo_sum != total_qty:
            raise ValueError("FIFO 明细扣减合计与出场单总吨数不一致")

        stored_dt = datetime.fromisoformat(self.time_provenance.stored_time)
        if stored_dt.tzinfo is not None:
            raise ValueError("stored_time 须为无时区原始钟面时间")
        if (
            self.delivered_at.utcoffset() != timedelta(minutes=self.time_provenance.offset_minutes)
            or self.delivered_at.replace(tzinfo=None) != stored_dt
        ):
            raise ValueError("出场时间与时区偏移声明不一致")

        canonical_body = {
            "contract_version": self.contract_version,
            "evidence_kind": self.evidence_kind,
            "verification_scope": self.verification_scope,
            "historical_source_identity_verified": self.historical_source_identity_verified,
            "source_system": self.source_system,
            "source_instance": self.source_instance,
            "stockout_id": self.stockout_id,
            "stockout_no": self.stockout_no,
            "yard_id": self.yard_id,
            "coal_type": self.coal_type,
            "quantity_tonnes": self.quantity_tonnes,
            "destination_text": self.destination_text,
            "delivered_at": self.delivered_at.isoformat(),
            "status": self.status,
            "fifo": [
                {
                    "stockin_id": it.stockin_id,
                    "stockin_no": it.stockin_no,
                    "stocked_at": it.stocked_at.isoformat(),
                    "quantity_tonnes": it.quantity_tonnes,
                    "remaining_after_tonnes": it.remaining_after_tonnes,
                }
                for it in self.fifo
            ],
            "time_provenance": {
                "kind": self.time_provenance.kind,
                "offset_minutes": self.time_provenance.offset_minutes,
                "evidence": self.time_provenance.evidence,
                "declared_by": self.time_provenance.declared_by,
                "stored_time": self.time_provenance.stored_time,
            },
        }
        encoded = json.dumps(canonical_body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        expected_sha = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        if expected_sha != self.content_sha256:
            raise ValueError("煤场账面出场依据 content_sha256 校验不通过，疑似篡改或口径不一致")
        return self


class UnitBunkerMapping(ContractModel):
    unit_code: Annotated[Identity, Field(max_length=16)]
    bunker_window_from: SafeAwareDatetime
    bunker_window_to: SafeAwareDatetime
    mapping_basis: Literal["operator_declared_bunker_delivery"]
    mapping_evidence: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("unit_code", "mapping_evidence")
    @classmethod
    def check_mapping_text(cls, value: str) -> str:
        return _check_storable(value)

    @model_validator(mode="after")
    def validate_window(self) -> "UnitBunkerMapping":
        if self.bunker_window_from >= self.bunker_window_to:
            raise ValueError("上仓供煤窗口结束时间必须晚于开始时间")
        return self


class YardConsumptionEvidenceCreate(ContractModel):
    request_id: UUID
    yard_accounting: YardAccountingPayload
    unit_mapping: UnitBunkerMapping

    @model_validator(mode="after")
    def check_delivery_before_window_end(self) -> "YardConsumptionEvidenceCreate":
        if self.yard_accounting.delivered_at >= self.unit_mapping.bunker_window_to:
            raise ValueError("煤场出场时间不能晚于或等于声明的上仓供煤窗口结束时间")
        return self

    def serialize_for_storage(self) -> tuple[str, str]:
        doc = {
            "contract_version": "yard-energy-consumption/v1",
            "consumption_scope": "bunker_delivery_fifo_scenario",
            "is_direct_furnace_metering": False,
            "yard_accounting": self.yard_accounting.model_dump(mode="json"),
            "unit_mapping": {
                "unit_code": self.unit_mapping.unit_code,
                "bunker_window_from": utc_text(self.unit_mapping.bunker_window_from),
                "bunker_window_to": utc_text(self.unit_mapping.bunker_window_to),
                "mapping_basis": self.unit_mapping.mapping_basis,
                "mapping_evidence": self.unit_mapping.mapping_evidence,
            },
        }
        encoded = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return encoded, digest


class StockoutBatchMeasurementLink(ContractModel):
    yard_stockin_id: Identity
    yard_stockin_no: Identity
    measurement_evidence_id: Annotated[int, Field(strict=True, ge=1, le=9223372036854775807)]
    batch_mapping_evidence: Annotated[str, Field(min_length=1, max_length=300)]

    @field_validator("yard_stockin_id", "yard_stockin_no", "batch_mapping_evidence")
    @classmethod
    def check_link_text(cls, value: str) -> str:
        return _check_storable(value)


class StockoutPreviewRequest(ContractModel):
    consumption_evidence_id: Annotated[int, Field(strict=True, ge=1, le=9223372036854775807)]
    batch_measurements: Annotated[list[StockoutBatchMeasurementLink], Field(min_length=1, max_length=100)]
    conditions: Conditions


def consumption_evidence_dict(row) -> dict:
    stored = json.loads(row.content_json)
    return {
        "id": row.id,
        "request_id": row.request_id,
        **stored,
        "accounting_sha256": row.accounting_sha256,
        "record_sha256": row.record_sha256,
        "created_by": row.created_by,
        "created_at": row.created_at,
    }


def compute_weighted_stockout_lhv(
    stored_consumption: dict,
    links: list[StockoutBatchMeasurementLink],
    measurements_by_id: dict[int, dict],
    conditions: Conditions,
) -> tuple[float, dict]:
    mapping = stored_consumption["unit_mapping"]
    win_from = datetime.fromisoformat(mapping["bunker_window_from"].replace("Z", "+00:00"))
    win_to = datetime.fromisoformat(mapping["bunker_window_to"].replace("Z", "+00:00"))
    if not (win_from <= conditions.ts < win_to):
        raise ValueError("工况时间不在声明的上仓供煤窗口内（左闭右开）")

    yard_acc = stored_consumption["yard_accounting"]
    delivered_at = datetime.fromisoformat(yard_acc["delivered_at"])
    if delivered_at > conditions.ts:
        raise ValueError("不能使用工况发生后才出场的煤场记录")
    if conditions.aux_power_mw >= conditions.load_mw:
        raise ValueError("厂用电必须小于负荷")

    fifo_items = yard_acc["fifo"]
    expected_keys = {(it["stockin_id"], it["stockin_no"]): Decimal(it["quantity_tonnes"]) for it in fifo_items}

    link_keys = [(lk.yard_stockin_id, lk.yard_stockin_no) for lk in links]
    if len(set(link_keys)) != len(link_keys) or set(link_keys) != set(expected_keys):
        raise ValueError("必须且仅能为出场单 FIFO 明细中的每个入场批次提供唯一化验依据关联")

    total_tonnes = Decimal(yard_acc["quantity_tonnes"])
    weighted_heat_kj_t = Decimal("0")
    batch_breakdown = []

    for link in links:
        key = (link.yard_stockin_id, link.yard_stockin_no)
        taken_tonnes = expected_keys[key]
        ev = measurements_by_id[link.measurement_evidence_id]
        m = Measurement.model_validate(ev["measurement"])
        if m.measured_at > conditions.ts:
            raise ValueError(f"批次 {link.yard_stockin_no} 化验时间晚于工况时间")
        factor = Decimal("4.1868") if m.unit == "kcal/kg" else Decimal("1")
        lhv_kj_kg = Decimal(str(m.value)) * factor
        weighted_heat_kj_t += taken_tonnes * lhv_kj_kg
        batch_breakdown.append(
            {
                "yard_stockin_id": link.yard_stockin_id,
                "yard_stockin_no": link.yard_stockin_no,
                "taken_tonnes": f"{taken_tonnes:.3f}",
                "weight_share": round(float(taken_tonnes / total_tonnes), 6),
                "measurement_evidence_id": link.measurement_evidence_id,
                "measurement_sha256": ev["content_sha256"],
                "quality_source_instance": m.source_instance,
                "quality_batch_id": m.batch_id,
                "quality_test_id": m.test_id,
                "batch_lhv_kj_kg": float(round(lhv_kj_kg, 4)),
                "batch_mapping_evidence": link.batch_mapping_evidence,
            }
        )

    weighted_lhv_kj_kg = float(round(weighted_heat_kj_t / total_tonnes, 4))
    lineage = {
        "contract_version": "yard-energy-consumption/v1",
        "consumption_scope": "bunker_delivery_fifo_scenario",
        "is_direct_furnace_metering": False,
        "consumption_evidence_id": stored_consumption["id"],
        "yard_source_instance": yard_acc["source_instance"],
        "stockout_id": yard_acc["stockout_id"],
        "stockout_no": yard_acc["stockout_no"],
        "total_stockout_tonnes": yard_acc["quantity_tonnes"],
        "delivered_at": yard_acc["delivered_at"],
        "accounting_sha256": stored_consumption["accounting_sha256"],
        "record_sha256": stored_consumption["record_sha256"],
        "unit_mapping": mapping,
        "snapshot_at_utc": utc_text(conditions.ts),
        "weighted_coal_lhv_kj_kg": weighted_lhv_kj_kg,
        "batch_weights": batch_breakdown,
    }
    return weighted_lhv_kj_kg, lineage
