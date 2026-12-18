"""每次使用独立的事务，await 返回时其他连接可读到新状态。"""

import logging
from uuid import UUID

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.persistence.models.run_span import RunSpanRow

logger = logging.getLogger(__name__)


class SpanStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def insert(self, row: RunSpanRow) -> None:
        async with self.sessions.begin() as session:
            session.add(row)

    async def finish(self, span_id: UUID, **changes) -> None:
        statement = update(RunSpanRow).where(
            RunSpanRow.span_id == span_id,
            RunSpanRow.status == "running",
        )
        async with self.sessions.begin() as session:
            await session.execute(statement.values(**changes))

    async def list_by_run(self, run_id: str, user_id: str) -> list[dict]:
        """时间线只读取摘要，避免每次刷新都传输完整的模型上下文。"""
        span = RunSpanRow
        # 前端发给根图的最后一条消息是本轮提问。
        question = span.inputs["messages"][-1]["content"].astext
        title = case((span.span_type == "agent", func.left(question, 120)))
        statement = select(
            span.span_id, span.parent_span_id, span.name, span.span_type,
            span.status, span.start_time, span.end_time, span.duration_ms,
            span.metadata_json.label("metadata"), title.label("question"),
        )
        statement = statement.where(span.run_id == run_id, span.user_id == user_id)
        statement = statement.order_by(span.start_time, span.span_id)
        async with self.sessions() as session:
            rows = await session.execute(statement)
            return [dict(row) for row in rows.mappings()]

    async def get_detail(self, run_id: str, user_id: str, span_id: UUID) -> dict | None:
        span = RunSpanRow
        statement = select(span.inputs, span.outputs, span.error)
        statement = statement.where(
            span.run_id == run_id, span.user_id == user_id, span.span_id == span_id,
        )
        async with self.sessions() as session:
            rows = await session.execute(statement)
            detail = rows.mappings().one_or_none()
            return dict(detail) if detail is not None else None

    async def recover_orphans(self) -> None:
        # 与 RunManager 一样仅用于单进程启动。后台记忆可能在 Run 成功后才中断。
        statement = update(RunSpanRow).where(RunSpanRow.status == "running")
        statement = statement.values(status="interrupted", error="服务重启前追踪中断")
        try:
            async with self.sessions.begin() as session:
                await session.execute(statement)
        except Exception as exc:
            logger.warning("清理遗留追踪记录失败：%s", type(exc).__name__)
