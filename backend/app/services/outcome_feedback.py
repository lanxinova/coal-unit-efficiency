"""燃烧优化建议执行效果归因、负荷/煤质干扰控制与策略反馈汇总。"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, field_validator


def _finite(value):
    if isinstance(value, bool):
        raise ValueError("数值不能为布尔值")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


Finite = Annotated[float, BeforeValidator(_finite), Field(allow_inf_nan=False)]


class OutcomeVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    baseline_snapshot_id: Annotated[int, Field(strict=True, ge=1)]
    post_snapshot_id: Annotated[int, Field(strict=True, ge=1)]
    executed_action: Annotated[str, Field(min_length=1, max_length=300, pattern=r"\S")]
    executed_at: AwareDatetime
    max_load_drift_pct: Annotated[Finite, Field(gt=0, le=20.0)] = 5.0
    max_coal_lhv_drift_pct: Annotated[Finite, Field(gt=0, le=20.0)] = 3.0
    review_notes: Annotated[str, Field(max_length=500)] = ""

    @field_validator("executed_action", "review_notes")
    @classmethod
    def no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("文本不能包含零字符")
        return value.strip()


def evaluate_execution_outcome(
    *,
    suggestion,
    base_snap,
    base_eff,
    post_snap,
    post_eff,
    req: OutcomeVerifyRequest,
    standard_coal_price: float,
) -> dict:
    load_drift_pct = round(abs(post_snap.load_mw - base_snap.load_mw) / max(base_snap.load_mw, 1e-6) * 100.0, 3)
    lhv_drift_pct = round(abs(post_snap.coal_lhv - base_snap.coal_lhv) / max(base_snap.coal_lhv, 1e-6) * 100.0, 3)
    o2_delta = round(post_snap.flue_o2 - base_snap.flue_o2, 3)

    load_confounded = load_drift_pct > req.max_load_drift_pct
    lhv_confounded = lhv_drift_pct > req.max_coal_lhv_drift_pct
    if load_confounded and lhv_confounded:
        confounding_status = "CONFOUNDED_LOAD_AND_COAL"
    elif load_confounded:
        confounding_status = "CONFOUNDED_LOAD_SHIFT"
    elif lhv_confounded:
        confounding_status = "CONFOUNDED_COAL_LHV_SHIFT"
    else:
        confounding_status = "VALID_COMPARABLE"

    predicted_drop = round(float(suggestion.predicted_coal_rate_drop), 3)
    predicted_saving = round(float(suggestion.predicted_saving_yuan_day), 2)
    measured_drop = round(float(base_eff.net_coal_rate - post_eff.net_coal_rate), 3)
    prediction_error = round(measured_drop - predicted_drop, 3)

    gen_kwh_day = post_snap.load_mw * 24.0 * 1000.0
    raw_measured_saving = round((measured_drop * gen_kwh_day / 1_000_000.0) * standard_coal_price, 2)
    # 存在负荷或煤质显著干扰时，不把毛差值归因为优化建议实测收益
    attributed_measured_saving = raw_measured_saving if confounding_status == "VALID_COMPARABLE" else 0.0

    if confounding_status != "VALID_COMPARABLE":
        verdict = "CONFOUNDED_INCONCLUSIVE"
    elif measured_drop < 0:
        verdict = "DEGRADED_REVIEW_REQUIRED"
    elif measured_drop >= 0.5 * predicted_drop and measured_drop > 0:
        verdict = "EFFECTIVE_CONFIRMED"
    else:
        verdict = "UNDERPERFORMED"

    evidence = {
        "tolerances": {
            "max_load_drift_pct": req.max_load_drift_pct,
            "max_coal_lhv_drift_pct": req.max_coal_lhv_drift_pct,
        },
        "baseline": {
            "snapshot_id": base_snap.id,
            "ts": base_snap.ts.isoformat(),
            "load_mw": base_snap.load_mw,
            "coal_lhv": base_snap.coal_lhv,
            "flue_o2": base_snap.flue_o2,
            "net_coal_rate": base_eff.net_coal_rate,
        },
        "post_execution": {
            "snapshot_id": post_snap.id,
            "ts": post_snap.ts.isoformat(),
            "load_mw": post_snap.load_mw,
            "coal_lhv": post_snap.coal_lhv,
            "flue_o2": post_snap.flue_o2,
            "net_coal_rate": post_eff.net_coal_rate,
        },
        "unadjusted_raw_saving_yuan_day": raw_measured_saving,
        "attributed_measured_saving_yuan_day": attributed_measured_saving,
    }

    return {
        "predicted_coal_rate_drop": predicted_drop,
        "predicted_saving_yuan_day": predicted_saving,
        "measured_coal_rate_drop": measured_drop,
        "measured_saving_yuan_day": attributed_measured_saving,
        "prediction_error_g_kwh": prediction_error,
        "load_drift_pct": load_drift_pct,
        "coal_lhv_drift_pct": lhv_drift_pct,
        "o2_actual_delta": o2_delta,
        "confounding_status": confounding_status,
        "verdict": verdict,
        "evidence_json": evidence,
    }


def serialize_outcome(row, suggestion_code: str | None = None) -> dict:
    return {
        "id": row.id,
        "request_id": row.request_id,
        "suggestion_id": row.suggestion_id,
        "suggestion_code": suggestion_code,
        "unit_id": row.unit_id,
        "baseline_snapshot_id": row.baseline_snapshot_id,
        "post_snapshot_id": row.post_snapshot_id,
        "executed_action": row.executed_action,
        "executed_at": row.executed_at,
        "predicted": {
            "coal_rate_drop_g_kwh": row.predicted_coal_rate_drop,
            "saving_yuan_day": row.predicted_saving_yuan_day,
        },
        "measured": {
            "coal_rate_drop_g_kwh": row.measured_coal_rate_drop,
            "attributed_saving_yuan_day": row.measured_saving_yuan_day,
            "prediction_error_g_kwh": row.prediction_error_g_kwh,
        },
        "confounding_control": {
            "load_drift_pct": row.load_drift_pct,
            "coal_lhv_drift_pct": row.coal_lhv_drift_pct,
            "o2_actual_delta": row.o2_actual_delta,
            "status": row.confounding_status,
        },
        "verdict": row.verdict,
        "review_notes": row.review_notes,
        "evidence": row.evidence_json,
        "created_by": row.created_by,
        "created_at": row.created_at,
    }


def summarize_policy_feedback(rows: list, code_by_sugg_id: dict[int, str]) -> dict:
    total = len(rows)
    comparable = [r for r in rows if r.confounding_status == "VALID_COMPARABLE"]
    confounded = [r for r in rows if r.confounding_status != "VALID_COMPARABLE"]
    effective = [r for r in comparable if r.verdict == "EFFECTIVE_CONFIRMED"]
    underperformed = [r for r in comparable if r.verdict == "UNDERPERFORMED"]
    degraded = [r for r in comparable if r.verdict == "DEGRADED_REVIEW_REQUIRED"]

    if comparable:
        pred_mean = round(sum(r.predicted_coal_rate_drop for r in comparable) / len(comparable), 3)
        meas_mean = round(sum(r.measured_coal_rate_drop for r in comparable) / len(comparable), 3)
        err_mean = round(sum(r.prediction_error_g_kwh for r in comparable) / len(comparable), 3)
        overest_rate = round(sum(1 for r in comparable if r.prediction_error_g_kwh < 0) / len(comparable), 4)
        pred_saving_sum = round(sum(r.predicted_saving_yuan_day for r in comparable), 2)
        meas_saving_sum = round(sum(r.measured_saving_yuan_day for r in comparable), 2)
    else:
        pred_mean = meas_mean = err_mean = overest_rate = None
        pred_saving_sum = meas_saving_sum = 0.0

    if len(comparable) < 3:
        policy_action = "INSUFFICIENT_COMPARABLE_OUTCOMES"
    elif (err_mean is not None and err_mean <= -0.5) or len(degraded) > 0:
        policy_action = "RECALIBRATE_SENSITIVITY_OVERESTIMATING"
    else:
        policy_action = "POLICY_TRACKING_ACCEPTABLE"

    retrospective_failures = [
        {
            "suggestion_id": r.suggestion_id,
            "suggestion_code": code_by_sugg_id.get(r.suggestion_id),
            "verdict": r.verdict,
            "predicted_drop_g_kwh": r.predicted_coal_rate_drop,
            "measured_drop_g_kwh": r.measured_coal_rate_drop,
            "prediction_error_g_kwh": r.prediction_error_g_kwh,
            "review_notes": r.review_notes,
        }
        for r in (degraded + underperformed)
    ]

    return {
        "total_verified_outcomes": total,
        "comparable_count": len(comparable),
        "confounded_excluded_count": len(confounded),
        "effective_count": len(effective),
        "underperformed_count": len(underperformed),
        "degraded_count": len(degraded),
        "predicted_vs_measured_comparable": {
            "predicted_mean_drop_g_kwh": pred_mean,
            "measured_mean_drop_g_kwh": meas_mean,
            "mean_prediction_error_g_kwh": err_mean,
            "overestimation_rate": overest_rate,
            "total_predicted_saving_yuan_day": pred_saving_sum,
            "total_attributed_measured_saving_yuan_day": meas_saving_sum,
        },
        "policy_feedback_action": policy_action,
        "retrospective_failures": retrospective_failures,
    }


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
