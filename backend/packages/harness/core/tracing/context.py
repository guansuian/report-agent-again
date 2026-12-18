"""手动埋点从当前任务获取记录器，从 LangGraph 获取所属节点编号。"""

import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from langgraph.config import get_config

from core.tracing.recorder import TraceRecorder

logger = logging.getLogger(__name__)
current_recorder: ContextVar[TraceRecorder | None] = ContextVar("current_recorder", default=None)


@dataclass
class StepResult:
    output: Any = None
    error: BaseException | None = None


@asynccontextmanager
async def trace_step(name: str, inputs, *, span_type: str = "middleware"):
    result = StepResult()
    recorder = current_recorder.get()
    if recorder is None:
        yield result
        return

    span_id = uuid4()
    try:
        config = get_config()
        callbacks = config["callbacks"]
        await recorder.start_span(span_id, callbacks.parent_run_id, name, span_type, inputs)
    except Exception as exc:
        logger.warning("无法记录追踪步骤 %s：%s", name, type(exc).__name__)

    try:
        yield result
    except BaseException as exc:
        result.error = exc
        raise
    finally:
        await recorder.finish_span(span_id, result.output, error=result.error)
