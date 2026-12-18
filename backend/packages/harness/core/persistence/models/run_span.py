"""run_spans 每行保存一次执行，开始时插入，结束时更新同一行。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from core.persistence.base import Base


class RunSpanRow(Base):
    __tablename__ = "run_spans"
    __table_args__ = (Index("ix_run_spans_run_start", "run_id", "start_time"),)

    span_id: Mapped[UUID] = mapped_column(primary_key=True)
    parent_span_id: Mapped[UUID | None]
    run_id: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    span_type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float | None]
    inputs: Mapped[object | None] = mapped_column(JSONB(none_as_null=True))
    outputs: Mapped[object | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[dict] = mapped_column("metadata", JSONB)
