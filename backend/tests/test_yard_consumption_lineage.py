"""验证煤场出场 yard-accounting/v1 摘要核验、多批次 FIFO 加权热值折算与稳燃氧量窗口。"""
from copy import deepcopy
import hashlib
import json
from uuid import uuid4

import pytest

from app.models.operation import OperatingSnapshot
from tests.conftest import make_snapshot_payload

EVIDENCE_PATH = "/api/integration/yard-consumption-evidences"
PREVIEW_PATH = "/api/integration/coal-quality-preview/from-stockout"


def _signed_yard_accounting(
    *,
    stockout_id: str = "101",
    stockout_no: str = "OUT-SIM-20261201-01",
    taken_a: str = "60.000",
    taken_b: str = "40.000",
    total: str = "100.000",
) -> dict:
    body = {
        "contract_version": "yard-accounting/v1",
        "evidence_kind": "inventory_fifo_accounting",
        "verification_scope": "current_database_state_only",
        "historical_source_identity_verified": False,
        "source_system": "coal-yard-management",
        "source_instance": "synthetic-yard-main",
        "stockout_id": stockout_id,
        "stockout_no": stockout_no,
        "yard_id": "1",
        "coal_type": "动力煤",
        "quantity_tonnes": total,
        "destination_text": "模拟#1机组原煤仓",
        "delivered_at": "2026-12-01T08:30:00+08:00",
        "status": "COMPLETED",
        "fifo": [
            {
                "stockin_id": "11",
                "stockin_no": "IN-SIM-A",
                "stocked_at": "2026-11-28T09:00:00+08:00",
                "quantity_tonnes": taken_a,
                "remaining_after_tonnes": "40.000",
            },
            {
                "stockin_id": "12",
                "stockin_no": "IN-SIM-B",
                "stocked_at": "2026-11-29T10:00:00+08:00",
                "quantity_tonnes": taken_b,
                "remaining_after_tonnes": "80.000",
            },
        ],
        "time_provenance": {
            "kind": "caller_declared_offset",
            "offset_minutes": 480,
            "evidence": "模拟煤场交接班 UTC+08 记录",
            "declared_by": "yard-operator",
            "stored_time": "2026-12-01T08:30:00",
        },
    }
    encoded = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return {**body, "content_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest()}


def _save_measurement(client, headers, *, batch_id: str, test_id: str, kcal: float, stored_time: str = "2026-12-01T07:00:00") -> dict:
    resp = client.post(
        "/api/integration/coal-quality-measurements",
        headers=headers,
        json={
            "request_id": str(uuid4()),
            "measurement": {
                "source_system": "coal-quality-monitor",
                "source_instance": "synthetic-lab",
                "batch_id": batch_id,
                "test_id": test_id,
                "metric": "Qnet",
                "basis": "ar",
                "unit": "kcal/kg",
                "value": kcal,
                "measured_at": f"{stored_time}+08:00",
            },
            "time_provenance": {
                "kind": "caller_declared_offset",
                "offset_minutes": 480,
                "stored_time": stored_time,
                "evidence": "模拟化验室 UTC+08 声明",
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_yard_accounting_sha256_tamper_and_idempotency(
    client, unit_factory, eng_headers, viewer_headers, operator_headers
):
    unit = unit_factory(capacity_mw=600.0)
    payload = {
        "request_id": str(uuid4()),
        "yard_accounting": _signed_yard_accounting(),
        "unit_mapping": {
            "unit_code": unit.code,
            "bunker_window_from": "2026-12-01T00:00:00Z",
            "bunker_window_to": "2026-12-01T12:00:00Z",
            "mapping_basis": "operator_declared_bunker_delivery",
            "mapping_evidence": "模拟皮带值班记录：OUT-SIM-20261201-01 送入该机组原煤仓",
        },
    }
    assert client.post(EVIDENCE_PATH, json=payload).status_code == 401
    assert client.post(EVIDENCE_PATH, json=payload, headers=viewer_headers).status_code == 403

    # 篡改吨数或伪造历史来源认证标志但保留旧 SHA-256 必须被拦截
    tampered_tonnes = deepcopy(payload)
    tampered_tonnes["yard_accounting"]["destination_text"] = "被篡改去向"
    assert client.post(EVIDENCE_PATH, json=tampered_tonnes, headers=eng_headers).status_code == 422

    tampered_flag = deepcopy(payload)
    tampered_flag["yard_accounting"]["historical_source_identity_verified"] = True
    assert client.post(EVIDENCE_PATH, json=tampered_flag, headers=eng_headers).status_code == 422

    # 首次保存 201，原请求重放 200，篡改重放 409
    saved_resp = client.post(EVIDENCE_PATH, json=payload, headers=eng_headers)
    assert saved_resp.status_code == 201, saved_resp.text
    saved = saved_resp.json()
    assert saved["is_direct_furnace_metering"] is False
    assert saved["consumption_scope"] == "bunker_delivery_fifo_scenario"

    replay_resp = client.post(EVIDENCE_PATH, json=payload, headers=eng_headers)
    assert replay_resp.status_code == 200
    assert replay_resp.json() == saved

    assert client.post(EVIDENCE_PATH, json=payload, headers=operator_headers).status_code == 409
    listed = client.get(f"{EVIDENCE_PATH}?unit_code={unit.code}", headers=viewer_headers)
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1

    # 同一来源出场单若以不同摘要再次登记，返回 409 冲突
    conflicting_acc = _signed_yard_accounting(taken_a="50.000", taken_b="50.000", total="100.000")
    conflict_payload = {
        **deepcopy(payload),
        "request_id": str(uuid4()),
        "yard_accounting": conflicting_acc,
    }
    assert client.post(EVIDENCE_PATH, json=conflict_payload, headers=eng_headers).status_code == 409


def test_weighted_stockout_preview_matches_engine_and_enforces_boundaries(
    client, db, unit_factory, eng_headers
):
    unit = unit_factory(capacity_mw=600.0)
    cons = client.post(
        EVIDENCE_PATH,
        headers=eng_headers,
        json={
            "request_id": str(uuid4()),
            "yard_accounting": _signed_yard_accounting(),
            "unit_mapping": {
                "unit_code": unit.code,
                "bunker_window_from": "2026-12-01T00:00:00Z",
                "bunker_window_to": "2026-12-01T06:00:00Z",
                "mapping_basis": "operator_declared_bunker_delivery",
                "mapping_evidence": "模拟上煤交接单关联窗口",
            },
        },
    ).json()

    m_a = _save_measurement(client, eng_headers, batch_id="QA-1", test_id="T-1", kcal=5000.0)
    m_b = _save_measurement(client, eng_headers, batch_id="QA-2", test_id="T-2", kcal=4000.0)

    conditions = make_snapshot_payload(unit.id)
    conditions.pop("unit_id")
    conditions.pop("coal_lhv")
    conditions["ts"] = "2026-12-01T02:00:00Z"  # 对应北京时间 10:00，晚于 08:30 出场且在窗口内

    # 漏掉一个 FIFO 批次必须拒绝
    incomplete = {
        "consumption_evidence_id": cons["id"],
        "batch_measurements": [
            {
                "yard_stockin_id": "11",
                "yard_stockin_no": "IN-SIM-A",
                "measurement_evidence_id": m_a["id"],
                "batch_mapping_evidence": "模拟运单映射 A",
            }
        ],
        "conditions": conditions,
    }
    assert client.post(PREVIEW_PATH, json=incomplete, headers=eng_headers).status_code == 422

    # 完整两批次加权折算：0.6 * 5000 + 0.4 * 4000 = 4600 kcal/kg = 19259.28 kJ/kg
    full_req = {
        "consumption_evidence_id": cons["id"],
        "batch_measurements": [
            {
                "yard_stockin_id": "11",
                "yard_stockin_no": "IN-SIM-A",
                "measurement_evidence_id": m_a["id"],
                "batch_mapping_evidence": "模拟运单映射 A",
            },
            {
                "yard_stockin_id": "12",
                "yard_stockin_no": "IN-SIM-B",
                "measurement_evidence_id": m_b["id"],
                "batch_mapping_evidence": "模拟运单映射 B",
            },
        ],
        "conditions": conditions,
    }
    preview = client.post(PREVIEW_PATH, json=full_req, headers=eng_headers)
    assert preview.status_code == 200, preview.text
    res = preview.json()
    assert res["mode"] == "yard_stockout_evidenced_preview"
    assert res["is_direct_furnace_metering"] is False
    assert res["coal_lhv_kj_kg"] == pytest.approx(19259.28)
    assert res["consumption_lineage"]["accounting_sha256"] == cons["accounting_sha256"]
    assert len(res["consumption_lineage"]["batch_weights"]) == 2
    assert db.query(OperatingSnapshot).count() == 0

    # 与真实快照引擎同热值计算结果逐项一致
    direct = client.post(
        "/api/snapshots",
        headers=eng_headers,
        json={**conditions, "unit_id": unit.id, "coal_lhv": 19259.28},
    )
    assert direct.status_code == 201, direct.text
    assert res["efficiency"]["net_coal_rate"] == pytest.approx(direct.json()["net_coal_rate"])


def test_unit_combustion_window_regimes(client, unit_factory, viewer_headers):
    unit = unit_factory(capacity_mw=600.0)
    assert client.get(f"/api/integration/unit-combustion-window/{unit.code}?load_mw=240").status_code == 401

    deep = client.get(
        f"/api/integration/unit-combustion-window/{unit.code}?load_mw=240",
        headers=viewer_headers,
    )
    assert deep.status_code == 200, deep.text
    assert deep.json()["load_regime"] == "DEEP_PEAK_SHAVING"
    assert deep.json()["min_safe_vdaf_pct"] == 22.0

    high = client.get(
        f"/api/integration/unit-combustion-window/{unit.code}?load_mw=540",
        headers=viewer_headers,
    )
    assert high.status_code == 200
    assert high.json()["load_regime"] == "HIGH_LOAD"
    assert high.json()["min_safe_vdaf_pct"] == 15.0

    assert (
        client.get(
            f"/api/integration/unit-combustion-window/{unit.code}?load_mw=650",
            headers=viewer_headers,
        ).status_code
        == 422
    )
