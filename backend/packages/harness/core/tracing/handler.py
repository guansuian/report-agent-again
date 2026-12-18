"""将 LangChain 的成对通知映射到同一行，框架编号与业务 run_id 分开。"""

from langchain_core.callbacks import AsyncCallbackHandler

from core.tracing.recorder import TraceRecorder


class TraceCallbackHandler(AsyncCallbackHandler):
    def __init__(self, recorder: TraceRecorder):
        self.recorder = recorder

    async def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kwargs):
        name = kwargs.get("name") or "LangGraph"
        if parent_run_id is None:
            span_type = "agent"
        elif name.endswith((".before_agent", ".before_model", ".after_model", ".after_agent")):
            span_type = "middleware"
        else:
            span_type = "node"
        await self.recorder.start_span(run_id, parent_run_id, name, span_type, inputs)

    async def on_chain_end(self, outputs, *, run_id, **kwargs):
        await self.recorder.finish_span(run_id, outputs)

    async def on_chat_model_start(
        self, serialized, messages, *, run_id, parent_run_id=None, tags=None, metadata=None, **kwargs
    ):
        params = kwargs.get("invocation_params", {})
        model_name = (metadata or {}).get("ls_model_name") or params.get("model")
        name = model_name or kwargs.get("name") or "chat_model"
        inputs = {"messages": messages, "invocation_params": params}
        details = {"model_name": name, "tags": tags or []}
        await self.recorder.start_span(run_id, parent_run_id, name, "llm", inputs, details)

    async def on_llm_new_token(self, token, *, run_id, **kwargs):
        if token:
            self.recorder.first_token(run_id)

    async def on_llm_end(self, response, *, run_id, **kwargs):
        usage = []
        for batch in response.generations:
            for generation in batch:
                message = getattr(generation, "message", None)
                if getattr(message, "usage_metadata", None):
                    usage.append(message.usage_metadata)
        await self.recorder.finish_span(run_id, response, metadata={"usage": usage})

    async def on_tool_start(
        self, serialized, input_str, *, run_id, parent_run_id=None, inputs=None, **kwargs
    ):
        name = (serialized or {}).get("name") or kwargs.get("name") or "tool"
        arguments = inputs if inputs is not None else input_str
        await self.recorder.start_span(run_id, parent_run_id, name, "tool", arguments)

    async def on_tool_end(self, output, *, run_id, **kwargs):
        await self.recorder.finish_span(run_id, output)

    async def on_chain_error(self, error, *, run_id, **kwargs):
        await self.recorder.finish_span(run_id, error=error)

    on_llm_error = on_chain_error
    on_tool_error = on_chain_error
