"""参考 DeerFlow，只在根图注册一次追踪回调。"""

import logging
from contextlib import contextmanager

from core.persistence.engine import get_session_factory
from core.tracing.context import current_recorder
from core.tracing.handler import TraceCallbackHandler
from core.tracing.recorder import TraceRecorder
from core.tracing.store import SpanStore

logger = logging.getLogger(__name__)


@contextmanager
def run_tracing(record, config):
    """退出时恢复上下文。已创建的记忆任务仍持有本次记录器。"""
    recorder = None
    if record.tracing_enabled:
        sessions = get_session_factory()
        if sessions is None:
            logger.warning("运行 %s 没有 PostgreSQL 连接，无法记录链路", record.run_id)
        else:
            recorder = TraceRecorder(
                SpanStore(sessions), record.run_id, record.thread_id, record.user_id
            )
            config = dict(config)
            config["callbacks"] = [*config.get("callbacks", []), TraceCallbackHandler(recorder)]

    marker = current_recorder.set(recorder)
    try:
        yield config
    finally:
        current_recorder.reset(marker)
