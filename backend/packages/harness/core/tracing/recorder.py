"""记录本次运行的执行步骤。仅保留未结束步骤的计时信息。"""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from uuid import UUID

from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import BaseModel

from core.persistence.models.run_span import RunSpanRow
from core.runtime.serialization import serialize_lc_object
from core.tracing.store import SpanStore

logger = logging.getLogger(__name__)

_SECRET = re.compile(
    r"(?:^|[_-])(?:authorization|cookie|password|token|secret|api[_-]?key|device[_-]fingerprint)$",
    re.I,
)
_CREDENTIAL = re.compile(
    r"""(?i)\b(bearer\s+|(?:api[_-]?key|password|(?:access[_-]?)?token|secret)["']?\s*[:=]\s*["']?)[^"'\s,;&}]+"""
)


def snapshot(value):
    """只采集业务字段，不复制客户端、运行时、请求身份或回调对象。"""
    if isinstance(value, ModelRequest):
        value = {
            "system_message": value.system_message,
            "messages": value.messages,
            "state": value.state,
            "model_settings": value.model_settings,
            "tool_choice": value.tool_choice,
            "tools": [convert_to_openai_tool(tool) for tool in value.tools],
        }
    elif isinstance(value, ToolCallRequest):
        value = {"tool_call": value.tool_call, "state": value.state}
    elif isinstance(value, Command):
        value = {"update": value.update, "goto": value.goto, "resume": value.resume, "graph": value.graph}
    elif isinstance(value, BaseModel):
        # LLMResult 的 message 声明为基类，按实际类型导出才能保留 tool_calls 等字段。
        value = value.model_dump(serialize_as_any=True)

    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            key = str(key)
            if _SECRET.search(key):
                result[key] = "[已脱敏]"
            else:
                result[key] = snapshot(item)
        return result
    if isinstance(value, (tuple, list)):
        return [snapshot(item) for item in value]
    if isinstance(value, str):
        return _CREDENTIAL.sub(r"\1[已脱敏]", value).replace("\x00", "\\u0000")
    return serialize_lc_object(value)


@dataclass
class ActiveSpan:
    started: float
    name: str
    metadata: dict


class TraceRecorder:
    def __init__(self, store: SpanStore, run_id: str, thread_id: str, user_id: str | None):
        self._run_loop = asyncio.get_running_loop()
        self.store = store
        self.run_id = run_id
        self.thread_id = thread_id
        self.user_id = user_id
        self.active: dict[UUID, ActiveSpan] = {}

    async def _write(self, operation) -> None:
        """同步工具的回调可能在临时事件循环执行，数据库连接只能在原循环使用。"""
        if asyncio.get_running_loop() is self._run_loop:
            await operation
            return

        # 把写入交回本轮 Agent 的事件循环，等事务提交后再让工具继续。
        future = asyncio.run_coroutine_threadsafe(operation, self._run_loop)
        await asyncio.wrap_future(future)

    async def start_span(
        self,
        span_id: UUID,
        parent_span_id: UUID | None,
        name: str,
        span_type: str,
        inputs,
        metadata: dict | None = None,
    ) -> None:
        try:
            details = snapshot(metadata or {})
            if name == "SummarizationMiddleware.before_model":
                details["before_message_count"] = len(inputs["messages"])
            row = RunSpanRow(
                span_id=span_id,
                parent_span_id=parent_span_id,
                run_id=self.run_id,
                thread_id=self.thread_id,
                user_id=self.user_id,
                name=name,
                span_type=span_type,
                status="running",
                start_time=datetime.now(UTC),
                inputs=snapshot(inputs),
                metadata_json=details,
            )
            await self._write(self.store.insert(row))
            # 本步骤计时不包含自身 INSERT 的等待时间。
            self.active[span_id] = ActiveSpan(perf_counter(), name, details)
        except Exception as exc:
            # 数据库异常可能带整段 SQL 参数，避免把输入和凭据放进日志。
            logger.warning("追踪开始写入失败 span=%s %s", span_id, type(exc).__name__)

    def first_token(self, span_id: UUID) -> None:
        span = self.active.get(span_id)
        if span and "first_token_ms" not in span.metadata:
            span.metadata["first_token_ms"] = (perf_counter() - span.started) * 1000

    async def finish_span(
        self,
        span_id: UUID,
        outputs=None,
        *,
        error: BaseException | None = None,
        metadata: dict | None = None,
    ) -> None:
        span = self.active.pop(span_id, None)
        if span is None:
            return
        elapsed = (perf_counter() - span.started) * 1000
        try:
            status = "success"
            reason = None
            if error is not None:
                status = "interrupted" if isinstance(error, asyncio.CancelledError) else "error"
                reason = f"{type(error).__name__}: {error}"
            elif isinstance(outputs, ToolMessage) and outputs.status == "error":
                status = "error"
                reason = outputs.text

            span.metadata.update(metadata or {})
            if span.name == "SummarizationMiddleware.before_model" and error is None:
                compressed = bool(outputs and outputs.get("summary_text"))
                span.metadata["compressed"] = compressed
                count = span.metadata["before_message_count"]
                if compressed:
                    # 本项目返回的第一条是清除旧消息的指令，后面才是保留的消息。
                    count = len(outputs["messages"]) - 1
                span.metadata["after_message_count"] = count
            update = self.store.finish(
                span_id,
                status=status,
                duration_ms=elapsed,
                end_time=datetime.now(UTC),
                outputs=snapshot(outputs),
                metadata_json=snapshot(span.metadata),
                error=snapshot(reason),
            )
            await self._write(update)
        except Exception as exc:
            logger.warning("追踪结束写入失败 span=%s %s", span_id, type(exc).__name__)
