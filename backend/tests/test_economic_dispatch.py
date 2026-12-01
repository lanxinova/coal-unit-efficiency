"""验证电价、负荷、检修停运窗口、爬坡/启停成本与燃料单价协同情景比选。"""
from app.models.operation import OperatingSnapshot

PATH = "/api/dispatch/scenarios/compare"


def test_peak_valley_margin_tradeoff_and_part_load_penalty(client, db, unit_factory, viewer_headers):
    unit = unit_factory(capacity_mw=600.0, design_net_coal_rate=300.0, design_aux_ratio=5.0)
    assert client.post(PATH, json={}).status_code == 401

    # 3 个典型时段：谷段低电价（180 元/MWh，低于发电边际煤耗成本约 295 元/MWh）、平段、峰段高电价（580 元/MWh）
    slots = [
        {"slot_id": "VALLEY", "duration_hours": 4.0, "electricity_price_cny_mwh": 180.0, "dispatch_min_mw": 240.0, "dispatch_max_mw": 540.0},
        {"slot_id": "FLAT", "duration_hours": 4.0, "electricity_price_cny_mwh": 380.0, "dispatch_min_mw": 300.0, "dispatch_max_mw": 540.0},
        {"slot_id": "PEAK", "duration_hours": 4.0, "electricity_price_cny_mwh": 580.0, "dispatch_min_mw": 360.0, "dispatch_max_mw": 600.0},
    ]
    constraints = {
        "min_stable_load_mw": 240.0,
        "max_ramp_mw_per_hour": 120.0,
        "standard_coal_price_cny_per_tonne": 900.0,
        "startup_cost_cny": 120000.0,
        "part_load_heat_rate_penalty": 0.18,
        "initial_online": True,
        "initial_load_mw": 360.0,
    }
    # 方案 A：谷段压低至 240MW 减少亏损，峰段顶至 580MW 吃满高电价
    plan_a = [
        {"slot_id": "VALLEY", "target_load_mw": 240.0},
        {"slot_id": "FLAT", "target_load_mw": 420.0},
        {"slot_id": "PEAK", "target_load_mw": 580.0},
    ]
    # 方案 B：谷段仍高发 480MW 造成高煤耗亏损，峰段仅发 420MW
    plan_b = [
        {"slot_id": "VALLEY", "target_load_mw": 480.0},
        {"slot_id": "FLAT", "target_load_mw": 420.0},
        {"slot_id": "PEAK", "target_load_mw": 420.0},
    ]

    resp = client.post(
        PATH,
        headers=viewer_headers,
        json={
            "unit_code": unit.code,
            "slots": slots,
            "constraints": constraints,
            "plan_a": plan_a,
            "plan_b": plan_b,
            "assumption_evidence": "模拟现货分时电价与标煤900元/tce情景比选",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["scope"] == "explainable_simulation_readonly"
    assert data["plan_a"]["feasible"] is True and data["plan_b"]["feasible"] is True
    assert data["recommended_plan"] == "plan_a"
    assert data["margin_diff_cny"] > 0
    # 验证低负荷煤耗劣化：240MW（40%负荷）供电煤耗高于设计值 300 g/kWh
    assert data["plan_a"]["slot_details"][0]["effective_net_coal_rate_g_kwh"] > 315.0
    assert db.query(OperatingSnapshot).count() == 0


def test_maintenance_outage_startup_cost_and_ramp_violations(client, unit_factory, viewer_headers):
    unit = unit_factory(capacity_mw=600.0, design_net_coal_rate=300.0, design_aux_ratio=5.0)
    slots = [
        {"slot_id": "H1", "duration_hours": 2.0, "electricity_price_cny_mwh": 420.0, "dispatch_min_mw": 0.0, "dispatch_max_mw": 0.0, "maintenance_outage": True},
        {"slot_id": "H2", "duration_hours": 2.0, "electricity_price_cny_mwh": 520.0, "dispatch_min_mw": 240.0, "dispatch_max_mw": 600.0},
        {"slot_id": "H3", "duration_hours": 1.0, "electricity_price_cny_mwh": 560.0, "dispatch_min_mw": 240.0, "dispatch_max_mw": 600.0},
    ]
    constraints = {
        "min_stable_load_mw": 240.0,
        "max_ramp_mw_per_hour": 100.0,
        "standard_coal_price_cny_per_tonne": 850.0,
        "startup_cost_cny": 150000.0,
        "initial_online": False,
        "initial_load_mw": 0.0,
    }
    # 方案 A：严格遵守检修停运，H2 启机计入 15 万元启动成本，H3 爬坡 80 MW <= 100 MW/h
    plan_a = [
        {"slot_id": "H1", "target_load_mw": 0.0},
        {"slot_id": "H2", "target_load_mw": 300.0},
        {"slot_id": "H3", "target_load_mw": 380.0},
    ]
    # 方案 B：检修窗违规安排负荷 + H3 爬坡 250 MW 超限
    plan_b = [
        {"slot_id": "H1", "target_load_mw": 300.0},
        {"slot_id": "H2", "target_load_mw": 300.0},
        {"slot_id": "H3", "target_load_mw": 550.0},
    ]

    resp = client.post(
        PATH,
        headers=viewer_headers,
        json={
            "unit_code": unit.code,
            "slots": slots,
            "constraints": constraints,
            "plan_a": plan_a,
            "plan_b": plan_b,
            "assumption_evidence": "模拟计划检修停运与并网启机费用约束测试",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["plan_a"]["feasible"] is True
    assert data["plan_a"]["startup_count"] == 1
    assert data["plan_a"]["total_startup_cost_cny"] == 150000.0
    assert data["plan_b"]["feasible"] is False
    assert any("检修停运窗口" in v for v in data["plan_b"]["violations"])
    assert any("爬坡速率上限" in v for v in data["plan_b"]["violations"])
    assert data["recommended_plan"] == "plan_a"
