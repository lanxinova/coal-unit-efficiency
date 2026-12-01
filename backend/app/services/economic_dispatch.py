"""电价、负荷、检修窗口与燃料成本协同的可解释模拟决策引擎。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, model_validator

CENT = Decimal("0.01")
MILLI = Decimal("0.001")


def _finite_number(value):
    if isinstance(value, bool):
        raise ValueError("数值字段不能为布尔值")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


FiniteNum = Annotated[float, BeforeValidator(_finite_number), Field(allow_inf_nan=False)]
CodeStr = Annotated[str, Field(min_length=1, max_length=64, pattern=r"\S")]


def _r2(val: Decimal) -> float:
    return float(val.quantize(CENT, rounding=ROUND_HALF_UP))


def _r3(val: Decimal) -> float:
    return float(val.quantize(MILLI, rounding=ROUND_HALF_UP))


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketSlot(StrictInput):
    slot_id: CodeStr
    duration_hours: Annotated[FiniteNum, Field(gt=0, le=24)]
    electricity_price_cny_mwh: Annotated[FiniteNum, Field(ge=-1000, le=10000)]
    dispatch_min_mw: Annotated[FiniteNum, Field(ge=0, le=2000)] = 0.0
    dispatch_max_mw: Annotated[FiniteNum, Field(ge=0, le=2000)]
    maintenance_outage: StrictBool = False

    @model_validator(mode="after")
    def validate_bounds(self) -> "MarketSlot":
        if self.dispatch_max_mw < self.dispatch_min_mw:
            raise ValueError(f"时段 {self.slot_id} 调度上限不能小于下限")
        if self.maintenance_outage and self.dispatch_min_mw > 0:
            raise ValueError(f"检修停运时段 {self.slot_id} 强制下限必须为 0 MW")
        return self


class UnitDispatchConstraints(StrictInput):
    min_stable_load_mw: Annotated[FiniteNum, Field(gt=0, le=2000)]
    max_ramp_mw_per_hour: Annotated[FiniteNum, Field(gt=0, le=2000)]
    standard_coal_price_cny_per_tonne: Annotated[FiniteNum, Field(gt=0, le=10000)]
    startup_cost_cny: Annotated[FiniteNum, Field(ge=0, le=50_000_000)] = 120000.0
    part_load_heat_rate_penalty: Annotated[FiniteNum, Field(ge=0, le=1.0)] = 0.18
    initial_online: StrictBool = True
    initial_load_mw: Annotated[FiniteNum, Field(ge=0, le=2000)] = 0.0


class PlanSlotEntry(StrictInput):
    slot_id: CodeStr
    target_load_mw: Annotated[FiniteNum, Field(ge=0, le=2000)]


class EconomicScenarioCompareRequest(StrictInput):
    unit_code: Annotated[str, Field(min_length=1, max_length=16, pattern=r"\S")]
    slots: Annotated[list[MarketSlot], Field(min_length=1, max_length=168)]
    constraints: UnitDispatchConstraints
    plan_a: Annotated[list[PlanSlotEntry], Field(min_length=1, max_length=168)]
    plan_b: Annotated[list[PlanSlotEntry], Field(min_length=1, max_length=168)]
    assumption_evidence: Annotated[str, Field(min_length=1, max_length=300, pattern=r"\S")]

    @model_validator(mode="after")
    def validate_alignment(self) -> "EconomicScenarioCompareRequest":
        slot_ids = [s.slot_id for s in self.slots]
        if len(set(slot_ids)) != len(slot_ids):
            raise ValueError("时段编号不能重复")
        expected = set(slot_ids)
        for name, plan in (("plan_a", self.plan_a), ("plan_b", self.plan_b)):
            plan_ids = [p.slot_id for p in plan]
            if len(set(plan_ids)) != len(plan_ids) or set(plan_ids) != expected:
                raise ValueError(f"{name} 必须覆盖全部且仅覆盖已定义的时段")
        return self


def evaluate_dispatch_plan(
    *,
    slots: list[MarketSlot],
    plan_entries: list[PlanSlotEntry],
    capacity_mw: float,
    design_net_coal_rate: float,
    design_aux_ratio: float,
    constraints: UnitDispatchConstraints,
) -> tuple[dict, Decimal]:
    plan_by_slot = {p.slot_id: Decimal(str(p.target_load_mw)) for p in plan_entries}
    cap = Decimal(str(capacity_mw))
    design_rate = Decimal(str(design_net_coal_rate))
    aux_factor = Decimal("1") - Decimal(str(design_aux_ratio)) / Decimal("100")
    min_stable = Decimal(str(constraints.min_stable_load_mw))
    max_ramp_hr = Decimal(str(constraints.max_ramp_mw_per_hour))
    coal_price = Decimal(str(constraints.standard_coal_price_cny_per_tonne))
    startup_unit_cost = Decimal(str(constraints.startup_cost_cny))
    k_part = Decimal(str(constraints.part_load_heat_rate_penalty))

    prev_online = bool(constraints.initial_online)
    prev_load = Decimal(str(constraints.initial_load_mw)) if prev_online else Decimal("0")

    violations: list[str] = []
    slot_details: list[dict] = []
    total_net_mwh = Decimal("0")
    total_std_coal_t = Decimal("0")
    total_revenue = Decimal("0")
    total_fuel_cost = Decimal("0")
    total_startup_cost = Decimal("0")
    startup_count = 0

    for slot in slots:
        load = plan_by_slot[slot.slot_id]
        dur = Decimal(str(slot.duration_hours))
        price = Decimal(str(slot.electricity_price_cny_mwh))
        d_min = Decimal(str(slot.dispatch_min_mw))
        d_max = Decimal(str(slot.dispatch_max_mw))
        online = load > 0

        slot_issues: list[str] = []
        if slot.maintenance_outage:
            if online:
                slot_issues.append(f"时段 {slot.slot_id} 处于检修停运窗口，不允许安排发电负荷")
        else:
            if load < d_min or load > d_max:
                slot_issues.append(f"时段 {slot.slot_id} 出力偏离电网调度区间 [{slot.dispatch_min_mw}, {slot.dispatch_max_mw}] MW")
            if online and (load < min_stable or load > cap):
                slot_issues.append(f"时段 {slot.slot_id} 出力超出机组稳燃最小出力({constraints.min_stable_load_mw} MW)或额定容量({capacity_mw} MW)")

        if prev_online and online:
            max_delta = max_ramp_hr * dur
            if abs(load - prev_load) > max_delta:
                slot_issues.append(f"时段 {slot.slot_id} 相邻出力变化超过爬坡速率上限({float(max_delta):.1f} MW)")

        started = (not prev_online) and online
        startup_cost = startup_unit_cost if started else Decimal("0")
        if started:
            startup_count += 1

        if online:
            load_ratio = load / cap
            part_gap = Decimal("1") - load_ratio
            eff_net_coal_rate = design_rate * (Decimal("1") + k_part * part_gap * part_gap)
            net_mwh = load * aux_factor * dur
            std_coal_t = net_mwh * eff_net_coal_rate / Decimal("1000")
            revenue = net_mwh * price
            fuel_cost = std_coal_t * coal_price
        else:
            eff_net_coal_rate = Decimal("0")
            net_mwh = Decimal("0")
            std_coal_t = Decimal("0")
            revenue = Decimal("0")
            fuel_cost = Decimal("0")

        margin = revenue - fuel_cost - startup_cost
        violations.extend(slot_issues)

        total_net_mwh += net_mwh
        total_std_coal_t += std_coal_t
        total_revenue += revenue
        total_fuel_cost += fuel_cost
        total_startup_cost += startup_cost

        slot_details.append(
            {
                "slot_id": slot.slot_id,
                "maintenance_outage": slot.maintenance_outage,
                "target_load_mw": float(load),
                "online": online,
                "startup_triggered": started,
                "effective_net_coal_rate_g_kwh": _r2(eff_net_coal_rate),
                "net_energy_mwh": _r3(net_mwh),
                "standard_coal_tonnes": _r3(std_coal_t),
                "revenue_cny": _r2(revenue),
                "fuel_cost_cny": _r2(fuel_cost),
                "startup_cost_cny": _r2(startup_cost),
                "gross_margin_cny": _r2(margin),
                "violations": slot_issues,
            }
        )
        prev_online = online
        prev_load = load

    total_margin = total_revenue - total_fuel_cost - total_startup_cost
    avg_rate = (total_std_coal_t * Decimal("1000") / total_net_mwh) if total_net_mwh > 0 else Decimal("0")
    result = {
        "feasible": not violations,
        "violations": violations,
        "startup_count": startup_count,
        "total_net_energy_mwh": _r3(total_net_mwh),
        "weighted_net_coal_rate_g_kwh": _r2(avg_rate),
        "total_standard_coal_tonnes": _r3(total_std_coal_t),
        "total_revenue_cny": _r2(total_revenue),
        "total_fuel_cost_cny": _r2(total_fuel_cost),
        "total_startup_cost_cny": _r2(total_startup_cost),
        "total_gross_margin_cny": _r2(total_margin),
        "slot_details": slot_details,
    }
    return result, total_margin


def compare_economic_scenarios(
    *,
    unit_code: str,
    capacity_mw: float,
    design_net_coal_rate: float,
    design_aux_ratio: float,
    req: EconomicScenarioCompareRequest,
) -> dict:
    res_a, margin_a = evaluate_dispatch_plan(
        slots=req.slots,
        plan_entries=req.plan_a,
        capacity_mw=capacity_mw,
        design_net_coal_rate=design_net_coal_rate,
        design_aux_ratio=design_aux_ratio,
        constraints=req.constraints,
    )
    res_b, margin_b = evaluate_dispatch_plan(
        slots=req.slots,
        plan_entries=req.plan_b,
        capacity_mw=capacity_mw,
        design_net_coal_rate=design_net_coal_rate,
        design_aux_ratio=design_aux_ratio,
        constraints=req.constraints,
    )

    if res_a["feasible"] and not res_b["feasible"]:
        recommended = "plan_a"
    elif res_b["feasible"] and not res_a["feasible"]:
        recommended = "plan_b"
    elif not res_a["feasible"] and not res_b["feasible"]:
        recommended = "none_feasible"
    elif margin_a > margin_b:
        recommended = "plan_a"
    elif margin_b > margin_a:
        recommended = "plan_b"
    else:
        recommended = "equal"

    return {
        "scope": "explainable_simulation_readonly",
        "unit_code": unit_code,
        "unit_design_basis": {
            "capacity_mw": capacity_mw,
            "design_net_coal_rate_g_kwh": design_net_coal_rate,
            "design_aux_ratio_pct": design_aux_ratio,
        },
        "recommended_plan": recommended,
        "margin_diff_cny": _r2(margin_a - margin_b),
        "assumptions": [
            "只读模拟情景比较：不向 AGC/DCS 下发调度指令，不替代电力现货结算账单。",
            f"部分负荷煤耗劣化采用二次曲线：net_coal_rate = design_rate * (1 + {req.constraints.part_load_heat_rate_penalty} * (1 - P/P_rated)^2)。",
            f"标煤单价固定为 {req.constraints.standard_coal_price_cny_per_tonne} 元/tce；每次停机后再并网计入启停成本 {req.constraints.startup_cost_cny} 元。",
            f"调用方口径依据：{req.assumption_evidence}",
        ],
        "plan_a": res_a,
        "plan_b": res_b,
    }
