"""燃烧优化建议执行效果验证与干扰控制记录（预测收益与实测收益严格分列）。"""
from __future__ import annotations

from sqlalchemy import Float, ForeignKey, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..database import Base


class OptimizationOutcome(Base):
    __tablename__ = "optimization_outcomes"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    suggestion_id: Mapped[int] = mapped_column(
        ForeignKey("optimization_suggestions.id"), unique=True, index=True, nullable=False
    )
    unit_id: Mapped[int] = mapped_column(ForeignKey("coal_units.id"), index=True, nullable=False)
    baseline_snapshot_id: Mapped[int] = mapped_column(ForeignKey("operating_snapshots.id"), nullable=False)
    post_snapshot_id: Mapped[int] = mapped_column(ForeignKey("operating_snapshots.id"), nullable=False)

    executed_action: Mapped[str] = mapped_column(String(300), nullable=False)
    executed_at: Mapped[str] = mapped_column(String(40), nullable=False)

    # 预测值与实测值严格分离，不混用口径
    predicted_coal_rate_drop: Mapped[float] = mapped_column(Float, nullable=False)
    predicted_saving_yuan_day: Mapped[float] = mapped_column(Float, nullable=False)
    measured_coal_rate_drop: Mapped[float] = mapped_column(Float, nullable=False)
    measured_saving_yuan_day: Mapped[float] = mapped_column(Float, nullable=False)
    prediction_error_g_kwh: Mapped[float] = mapped_column(Float, nullable=False)

    # 负荷与煤质干扰核查
    load_drift_pct: Mapped[float] = mapped_column(Float, nullable=False)
    coal_lhv_drift_pct: Mapped[float] = mapped_column(Float, nullable=False)
    o2_actual_delta: Mapped[float] = mapped_column(Float, nullable=False)
    confounding_status: Mapped[str] = mapped_column(String(32), nullable=False)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False)

    review_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
