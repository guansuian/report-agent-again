"""在本地用真实 LangGraph 和模拟模型验证追踪，不请求模型或业务接口。"""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from core.agents.lead_agent.agent import build_middlewares
from core.agents.middlewares.memory_middleware import flush_background_writes
from core.agents.thread_state import ThreadState
from core.config.app_config import AppConfig
from core.runtime.runs.manager import RunManager
from core.tools.builtins import ask_clarification_tool
from core.tracing import factory
from core.tracing.context import current_recorder
from core.tracing.handler import TraceCallbackHandler
from core.tracing.recorder import TraceRecorder


def test_wait_for_writes_and_keep_input_snapshot():
    async def scenario():
        store = AsyncMock()
        recorder = TraceRecorder(store, "run", "thread", "owner")
        handler = TraceCallbackHandler(recorder)
        parent = uuid4()
        child = uuid4()
        inputs = {"district": ["鼓楼区"], "headers": {"Authorization": "Bearer abc"}}
        await handler.on_tool_start({"name": "lookup"}, "", inputs=inputs, run_id=child, parent_run_id=parent)
        store.insert.assert_awaited_once()
        row = store.insert.await_args.args[0]
        assert row.parent_span_id == parent
        assert row.status == "running"
        inputs["district"].clear()
        assert row.inputs["district"] == ["鼓楼区"]
        assert "abc" not in str(row.inputs)

        await handler.on_tool_end({"count": 3}, run_id=child)
        store.finish.assert_awaited_once()
        assert store.finish.await_args.args == (child,)
        changes = store.finish.await_args.kwargs
        assert changes["status"] == "success"
        assert changes["duration_ms"] >= 0
        assert changes["outputs"] == {"count": 3}
        assert not recorder.active

        failure = ToolMessage(content="查询失败", tool_call_id="x", status="error")
        await handler.on_tool_start({"name": "lookup"}, "", run_id=child, parent_run_id=parent)
        await handler.on_tool_end(failure, run_id=child)
        assert store.finish.await_args.kwargs["status"] == "error"
        assert store.finish.await_args.kwargs["error"] == "查询失败"

    asyncio.run(scenario())


def test_model_first_token_error_and_cancel():
    async def scenario():
        store = AsyncMock()
        recorder = TraceRecorder(store, "run", "thread", "owner")
        handler = TraceCallbackHandler(recorder)
        model_id = uuid4()
        await handler.on_chat_model_start({}, [[]], run_id=model_id, tags=["middleware:summarize"])
        await handler.on_llm_new_token("", run_id=model_id)
        assert "first_token_ms" not in recorder.active[model_id].metadata
        await handler.on_llm_new_token("首", run_id=model_id)
        first = recorder.active[model_id].metadata["first_token_ms"]
        await handler.on_llm_new_token("字", run_id=model_id)
        await handler.on_llm_error(ValueError("Bearer secret123"), run_id=model_id)
        changes = store.finish.await_args.kwargs
        assert changes["metadata_json"]["first_token_ms"] == first
        assert changes["status"] == "error"
        assert "secret123" not in changes["error"]

        node_id = uuid4()
        await handler.on_chain_start(None, {}, name="model", run_id=node_id)
        await handler.on_chain_error(asyncio.CancelledError(), run_id=node_id)
        assert store.finish.await_args.kwargs["status"] == "interrupted"
        assert not recorder.active

    asyncio.run(scenario())


class StubModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@tool
async def lookup(area: str) -> str:
    """查询示例区域。"""
    await asyncio.sleep(0)
    return area


def test_sync_tool_writes_on_run_loop():
    """同步工具由 LangChain 放在线程池中，数据库连接只能在原事件循环上使用。"""
    @tool
    def sync_lookup(area: str) -> str:
        """查询区域。"""
        if area == "失败":
            raise ValueError("查询失败")
        return area

    async def scenario():
        run_loop = asyncio.get_running_loop()
        writes = []

        async def insert(row):
            writes.append((row.status, asyncio.get_running_loop()))

        async def finish(span_id, **changes):
            writes.append((changes["status"], asyncio.get_running_loop()))

        store = AsyncMock()
        store.insert.side_effect = insert
        store.finish.side_effect = finish
        recorder = TraceRecorder(store, "run", "thread", "owner")
        config = {"callbacks": [TraceCallbackHandler(recorder)]}
        assert await sync_lookup.ainvoke({"area": "鼓楼区"}, config) == "鼓楼区"
        with pytest.raises(ValueError, match="查询失败"):
            await sync_lookup.ainvoke({"area": "失败"}, config)
        assert [status for status, _ in writes] == ["running", "success", "running", "error"]
        assert all(loop is run_loop for _, loop in writes)
        assert not recorder.active

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


@pytest.mark.parametrize("clarify", [False, True])
def test_parallel_tools_and_background_memory(monkeypatch, clarify):
    async def scenario():
        store = AsyncMock()
        monkeypatch.setattr(factory, "get_session_factory", lambda: object())
        monkeypatch.setattr(factory, "SpanStore", lambda sessions: store)
        manager = RunManager()
        record = await manager.create_run("r1", "t1", tracing_enabled=True)
        assert (await manager.fetch("r1"))["tracing_enabled"]
        calls = [
            {"id": "a", "name": "lookup", "args": {"area": "鼓楼区"}},
            {"id": "b", "name": "lookup", "args": {"area": "玄武区"}},
        ]
        if clarify:
            calls.append({"id": "c", "name": "ask_clarification", "args": {"question": "哪天？"}})
        model = StubModel(responses=[AIMessage(content="", tool_calls=calls), AIMessage(content="完成")])
        messages = [{"role": "user", "content": "查询南京市各区的蚊虫监测量"}]
        cfg = AppConfig()
        cfg.memory.enabled = True
        cfg.summarization.enabled = True
        cfg.tool_artifacts.enabled = True
        release = asyncio.Event()

        async def write(**kwargs):
            await release.wait()
            return {"saved": True}

        memory = AsyncMock()
        memory.get_context.return_value = "示例记忆"
        memory.add.side_effect = write
        middleware = build_middlewares(
            cfg, model, memory_manager=memory, user_id="u1", input_messages=messages
        )
        graph = create_agent(
            model=model, tools=[lookup, ask_clarification_tool],
            middleware=middleware, state_schema=ThreadState,
        )
        config = {"configurable": {"thread_id": "t1"}}
        with factory.run_tracing(record, config) as run_config:
            await graph.ainvoke({"messages": messages, "summary_text": "原摘要"}, run_config)
        assert current_recorder.get() is None
        assert "callbacks" not in config
        release.set()
        await flush_background_writes(timeout=2)

        rows = {c.args[0].span_id: c.args[0] for c in store.insert.await_args_list}
        results = {c.args[0]: c.kwargs for c in store.finish.await_args_list}
        assert rows.keys() == results.keys()
        assert all(r.run_id == "r1" for r in rows.values())
        assert all(v["status"] == "success" for v in results.values())
        llm = next(r for r in rows.values() if r.span_type == "llm")
        generations = results[llm.span_id]["outputs"]["generations"]
        assert generations[0][0]["message"]["tool_calls"][0]["args"] == {"area": "鼓楼区"}
        check = next(r for r in rows.values() if r.name == "SummarizationMiddleware.before_model")
        assert results[check.span_id]["metadata_json"]["compressed"] is False
        background = next(r for r in rows.values() if r.name == "memory.add")
        assert rows[background.parent_span_id].name == "MemoryMiddleware.after_agent"
        assert results[background.span_id]["outputs"] == {"saved": True}
        inject = next(r for r in rows.values() if r.name == "DurableContextMiddleware")
        assert rows[inject.parent_span_id].name == "model"
        injected = results[inject.span_id]["outputs"]["messages"]
        summary = next(m for m in injected if m["additional_kwargs"].get("context_summary"))
        assert "原摘要" in summary["content"]
        tools = [r for r in rows.values() if r.span_type == "tool"]
        wrappers = [r for r in rows.values() if r.name == "ClarificationMiddleware"]
        if clarify:
            assert not tools
            assert "哪天" in str(results[wrappers[0].span_id]["outputs"])
        else:
            assert len({t.parent_span_id for t in tools}) == 2
            for step in tools:
                assert rows[step.parent_span_id].name == "tools"
                wrapper = next(r for r in wrappers if r.parent_span_id == step.parent_span_id)
                assert wrapper.inputs["tool_call"]["args"] == step.inputs

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_tracing_off_and_storage_errors(caplog):
    async def scenario():
        manager = RunManager()
        record = await manager.create_run("r0", "t1", tracing_enabled=False)
        with factory.run_tracing(record, {}) as config:
            assert "callbacks" not in config
            assert current_recorder.get() is None
        assert not (await manager.fetch("r0"))["tracing_enabled"]

        store = AsyncMock()
        store.insert.side_effect = RuntimeError("db-secret")
        recorder = TraceRecorder(store, "run", "thread", None)
        handler = TraceCallbackHandler(recorder)
        node = uuid4()
        await handler.on_chain_start(None, {}, run_id=node)
        await handler.on_chain_end({}, run_id=node)
        store.finish.assert_not_awaited()
        store.insert.side_effect = None
        store.finish.side_effect = RuntimeError("db-secret")
        await handler.on_chain_start(None, {}, run_id=node)
        await handler.on_chain_end({}, run_id=node)
        assert not recorder.active
        assert "db-secret" not in caplog.text
        assert "追踪开始写入失败" in caplog.text
        assert "追踪结束写入失败" in caplog.text

    asyncio.run(scenario())


def test_cancel_running_graph_keeps_cancellation(monkeypatch):
    from langgraph.graph import START, StateGraph

    async def scenario():
        store = AsyncMock()
        monkeypatch.setattr(factory, "get_session_factory", lambda: object())
        monkeypatch.setattr(factory, "SpanStore", lambda sessions: store)
        manager = RunManager()
        record = await manager.create_run("r2", "t2", tracing_enabled=True)
        entered = asyncio.Event()

        async def wait_node(state):
            entered.set()
            await asyncio.Event().wait()

        builder = StateGraph(ThreadState)
        builder.add_node("wait_node", wait_node)
        builder.add_edge(START, "wait_node")
        graph = builder.compile()

        with factory.run_tracing(record, {}) as config:
            task = asyncio.create_task(graph.ainvoke({"messages": []}, config))
            await entered.wait()
            assert store.insert.await_count == 2
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        statuses = [c.kwargs["status"] for c in store.finish.await_args_list]
        assert statuses == ["interrupted", "interrupted"]

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))
