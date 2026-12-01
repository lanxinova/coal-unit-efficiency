"""验证燃烧优化建议执行效果验证、负荷/煤质干扰控制、预测与实测收益分离及策略反馈。"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from tests.conftest import make_snapshot_payload


def _create_snap(client, headers, unit_id: int, ts: datetime, **overrides) -> dict:
    body = make_snapshot_payload(unit_id)
    body.update(overrides)
    body["ts"] = ts.isoformat()
    resp = client.post("/api/snapshots", headers=headers, json=body)
    assert resp.status_code == 201, resp.text
    latest = client.get(f"/api/snapshots/latest/{unit_id}", headers=headers)
    assert latest.status_code == 200, latest.text
    return latest.json()


def _create_adopted_suggestion(client, headers, unit_id: int) -> dict:
    gen = client.post("/api/optimization/generate", headers=headers, json={"unit_id": unit_id, "use_history": False})
    assert gen.status_code == 201, gen.text
    sugg = gen.json()
    adopted = client.patch(f"/api/optimization/{sugg['id']}", headers=headers, json={"status": "ADOPTED"})
    assert adopted.status_code == 200, adopted.text
    return adopted.json()


def test_outcome_verification_confounding_control_and_policy_feedback(
    client, unit_factory, eng_headers, viewer_headers
):
    unit = unit_factory(capacity_mw=600.0)
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    # 案例 1：未采纳建议不可验证；采纳后在负荷与煤质稳定窗口下确认有效降耗
    s_base1 = _create_snap(client, eng_headers, unit.id, t0, load_mw=500.0, coal_flow_tph=218.0, coal_lhv=20900.0, flue_o2=5.2, flue_gas_temp=138.0, fly_ash_carbon=3.5)
    gen1 = client.post("/api/optimization/generate", headers=eng_headers, json={"unit_id": unit.id, "use_history": False}).json()
    s_post1 = _create_snap(client, eng_headers, unit.id, t0 + timedelta(hours=1), load_mw=505.0, coal_flow_tph=216.0, coal_lhv=21000.0, flue_o2=3.5, flue_gas_temp=122.0, fly_ash_carbon=2.2)

    req1 = {
        "request_id": str(uuid4()),
        "baseline_snapshot_id": s_base1["id"],
        "post_snapshot_id": s_post1["id"],
        "executed_action": "模拟关小二次风总挡板并优化分离器转速，氧量由 5.2% 调至 3.5%",
        "executed_at": (t0 + timedelta(minutes=30)).isoformat(),
        "review_notes": "模拟前后负荷波动 1%，煤质热值基本稳定",
    }
    assert client.post(f"/api/optimization/{gen1['id']}/verify-outcome", json=req1).status_code == 401
    assert client.post(f"/api/optimization/{gen1['id']}/verify-outcome", headers=viewer_headers, json=req1).status_code == 403
    # PENDING 状态拒绝归因
    assert client.post(f"/api/optimization/{gen1['id']}/verify-outcome", headers=eng_headers, json=req1).status_code == 409

    assert client.patch(f"/api/optimization/{gen1['id']}", headers=eng_headers, json={"status": "ADOPTED"}).status_code == 200
    # 时间倒置快照拒绝
    reversed_req = {**req1, "baseline_snapshot_id": s_post1["id"], "post_snapshot_id": s_base1["id"]}
    assert client.post(f"/api/optimization/{gen1['id']}/verify-outcome", headers=eng_headers, json=reversed_req).status_code == 422

    v1 = client.post(f"/api/optimization/{gen1['id']}/verify-outcome", headers=eng_headers, json=req1)
    assert v1.status_code == 201, v1.text
    out1 = v1.json()
    assert out1["confounding_control"]["status"] == "VALID_COMPARABLE"
    assert out1["verdict"] == "EFFECTIVE_CONFIRMED"
    assert out1["measured"]["coal_rate_drop_g_kwh"] > 0
    assert out1["measured"]["attributed_saving_yuan_day"] > 0
    assert out1["predicted"]["coal_rate_drop_g_kwh"] == gen1["predicted_coal_rate_drop"]

    # 幂等重放 200，换新 request_id 重复归因同一建议拒绝 409
    replay1 = client.post(f"/api/optimization/{gen1['id']}/verify-outcome", headers=eng_headers, json=req1)
    assert replay1.status_code == 200 and replay1.json()["id"] == out1["id"]
    assert client.post(
        f"/api/optimization/{gen1['id']}/verify-outcome",
        headers=eng_headers,
        json={**req1, "request_id": str(uuid4())},
    ).status_code == 409

    # 案例 2：负荷剧烈波动（-16%）且煤质热值漂移（+8%）-> 标记为 CONFOUNDED_INCONCLUSIVE，归因收益置 0
    s_base2 = _create_snap(client, eng_headers, unit.id, t0 + timedelta(hours=2), load_mw=500.0, coal_flow_tph=218.0, coal_lhv=20900.0, flue_o2=5.0, flue_gas_temp=136.0)
    sugg2 = _create_adopted_suggestion(client, eng_headers, unit.id)
    s_post2 = _create_snap(client, eng_headers, unit.id, t0 + timedelta(hours=3), load_mw=420.0, coal_flow_tph=175.0, coal_lhv=22600.0, flue_o2=3.6, flue_gas_temp=120.0)
    v2 = client.post(
        f"/api/optimization/{sugg2['id']}/verify-outcome",
        headers=eng_headers,
        json={
            "request_id": str(uuid4()),
            "baseline_snapshot_id": s_base2["id"],
            "post_snapshot_id": s_post2["id"],
            "executed_action": "模拟调整二次风期间遭遇电网深调降负荷并换煤",
            "executed_at": (t0 + timedelta(hours=2, minutes=30)).isoformat(),
        },
    )
    assert v2.status_code == 201, v2.text
    out2 = v2.json()
    assert out2["confounding_control"]["status"] == "CONFOUNDED_LOAD_AND_COAL"
    assert out2["verdict"] == "CONFOUNDED_INCONCLUSIVE"
    assert out2["measured"]["attributed_saving_yuan_day"] == 0.0

    # 案例 3 与 4：负荷/煤质稳定但执行后排烟与飞灰含碳恶化、正平衡给煤量反升（负收益失败案例进入复盘）
    for idx in (4, 6):
        sb = _create_snap(client, eng_headers, unit.id, t0 + timedelta(hours=idx), load_mw=500.0, coal_flow_tph=216.0, coal_lhv=20900.0, flue_o2=5.2, flue_gas_temp=130.0, fly_ash_carbon=2.4)
        sg = _create_adopted_suggestion(client, eng_headers, unit.id)
        sp = _create_snap(client, eng_headers, unit.id, t0 + timedelta(hours=idx + 1), load_mw=502.0, coal_flow_tph=222.0, coal_lhv=20950.0, flue_o2=3.2, flue_gas_temp=152.0, fly_ash_carbon=5.0)
        res = client.post(
            f"/api/optimization/{sg['id']}/verify-outcome",
            headers=eng_headers,
            json={
                "request_id": str(uuid4()),
                "baseline_snapshot_id": sb["id"],
                "post_snapshot_id": sp["id"],
                "executed_action": "模拟过量关小二次风导致飞灰含碳与排烟温度双升",
                "executed_at": (t0 + timedelta(hours=idx, minutes=20)).isoformat(),
                "review_notes": "模拟负向效果，纳入策略复盘",
            },
        )
        assert res.status_code == 201, res.text
        assert res.json()["verdict"] == "DEGRADED_REVIEW_REQUIRED"
        assert res.json()["measured"]["coal_rate_drop_g_kwh"] < 0

    # 查询策略反馈汇总：4 条总记录 = 3 条可比 + 1 条干扰剔除；包含 2 条失败复盘并触发灵敏度重校准提示
    fb = client.get(f"/api/optimization/feedback-summary?unit_id={unit.id}", headers=viewer_headers)
    assert fb.status_code == 200, fb.text
    summary = fb.json()
    assert summary["total_verified_outcomes"] == 4
    assert summary["comparable_count"] == 3
    assert summary["confounded_excluded_count"] == 1
    assert summary["effective_count"] == 1
    assert summary["degraded_count"] == 2
    assert summary["policy_feedback_action"] == "RECALIBRATE_SENSITIVITY_OVERESTIMATING"
    assert len(summary["retrospective_failures"]) == 2
    assert summary["predicted_vs_measured_comparable"]["total_predicted_saving_yuan_day"] > 0
    assert (
        summary["predicted_vs_measured_comparable"]["total_attributed_measured_saving_yuan_day"]
        < summary["predicted_vs_measured_comparable"]["total_predicted_saving_yuan_day"]
    )
