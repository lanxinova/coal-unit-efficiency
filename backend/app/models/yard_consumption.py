"""煤场出场账面 FIFO 依据与机组上仓窗口声明的不可变血缘记录。"""
from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..database import Base


class YardConsumptionEvidence(Base):
    __tablename__ = "yard_consumption_evidence"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    source_instance: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    stockout_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    stockout_no: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    unit_code: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    valid_from: Mapped[str] = mapped_column(String(40), nullable=False)
    valid_to: Mapped[str] = mapped_column(String(40), nullable=False)
    accounting_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    record_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
