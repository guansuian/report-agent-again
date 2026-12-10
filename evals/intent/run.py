"""首次行动决策执行器：经过中间件，在 tools 节点执行前暂停，不判分。

参考 DeerFlow benchmark runner 的分工：读取用例、执行、逐条保存证据。
本执行器不访问公司接口、不连接业务数据库，也不读取或写入真实长期记忆。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from langchain.agents import create_agent
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, convert_to_messages
from langgraph.checkpoint.memory import InMemorySaver

from core.agents.lead_agent.agent import build_middlewares
from core.agents.lead_agent.prompt import apply_prompt_template
from core.agents.middlewares.memory_middleware import MemoryMiddleware
from core.agents.thread_state import ThreadState
from core.config.app_config import get_app_config
from core.models.factory import create_chat_model
from core.tools import get_available_tools

HERE = Path(__file__).resolve().parent
DEFAULT_DATASET = HERE / "datasets" / "base_cases.json"


class EmptyEvaluationMemory:
    """日期中间件仍正常运行，但记忆检索固定为空，不调用 mem0。"""

    async def get_context(self, user_id: str, query: str) -> str:
        return ""


class ModelEvidence(AsyncCallbackHandler):
    """记录最终模型输入与原始输出，防止中间件过滤后丢失决策证据。"""

    def __init__(self):
        self.requests = []
        self.responses = []

    async def on_chat_model_start(self, serialized, messages, *, run_id, tags=None, **kwargs):
        batches = []
        for batch in messages:
            batches.append([message.model_dump(mode="json") for message in batch])
        self.requests.append({
            "id": str(run_id),
            "tags": tags or [],
            "messages": batches,
        })

    async def on_llm_end(self, response, *, run_id, tags=None, **kwargs):
        messages = []
        for batch in response.generations:
            for generation in batch:
                messages.append(generation.message.model_dump(mode="json"))
        self.responses.append({
            "id": str(run_id),
            "tags": tags or [],
            "messages": messages,
        })


def load_dataset(path: Path) -> dict:
    """先检查用例结构，格式错误时不消耗模型调用。"""
    dataset = json.loads(path.read_text(encoding="utf-8"))
    if dataset.get("version") != 1 or not isinstance(dataset.get("cases"), list) or not dataset["cases"]:
        raise ValueError("用例集需要 version=1 和非空 cases 列表。")
    seen = set()
    for case in dataset["cases"]:
        case_id = case["id"]
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ValueError("用例 id 必须是非空且唯一的字符串。")
        seen.add(case_id)
        if not isinstance(case["input"], str) or not case["input"].strip():
            raise ValueError(f"{case_id}: input 必须为非空文本。")
        if not isinstance(case["history"], list):
            raise ValueError(f"{case_id}: history 必须是列表。")
        for message in case["history"]:
            if message["role"] not in ("user", "assistant", "tool") or not isinstance(message["content"], str):
                raise ValueError(f"{case_id}: history 只接受 user、assistant 或 tool 消息，content 必须是文本。")
        expected = case["expected"]
        required = {"tool": "required_any_tools", "clarification": "required_slots", "direct_answer": None}
        if expected["action"] not in required:
            raise ValueError(f"{case_id}: 不支持的 expected.action。")
        field = required[expected["action"]]
        if field and (not isinstance(expected.get(field), list) or not expected[field]):
            raise ValueError(f"{case_id}: 缺少非空列表 {field}。")
    return dataset


def load_fixture(case_id: str) -> dict:
    """只有导出题需要固定产物；不通过 expected 给模型暗示正确工具。"""
    if case_id != "base-create-export-001":
        return {}
    path = HERE / "fixtures" / "base-create-export-001.json"
    return json.loads(path.read_text(encoding="utf-8"))


async def run_case(case: dict, *, model, app_config, timeout: float = 60) -> dict:
    """每条用例新建图和内存检查点，不复用上一条的会话状态。"""
    evidence = ModelEvidence()
    started = time.perf_counter()
    record = {
        "id": case["id"], "category": case["category"],
        "history": case["history"], "input": case["input"], "expected": case["expected"],
        "status": "error", "actual": None, "error": None,
    }
    try:
        state = load_fixture(case["id"])
        record["initial_state"] = state.copy()
        messages = convert_to_messages(case["history"])
        messages.append(HumanMessage(content=case["input"]))
        state["messages"] = messages

        middlewares = build_middlewares(
            app_config, model,
            memory_manager=EmptyEvaluationMemory(),
            user_id="intent-evaluation",
            input_messages=[{"role": "user", "content": case["input"]}],
        )
        # 直接回答会走 aafter_agent，也必须禁止写入真实长期记忆。
        middlewares = [item for item in middlewares if not isinstance(item, MemoryMiddleware)]
        agent = create_agent(
            model=model,
            tools=get_available_tools(app_config=app_config),
            middleware=middlewares,
            system_prompt=apply_prompt_template(),
            state_schema=ThreadState,
            checkpointer=InMemorySaver(),
            interrupt_before=["tools"],
        )
        config = {
            "configurable": {"thread_id": f"intent-{uuid4().hex}"},
            "callbacks": [evidence],
        }
        result = await asyncio.wait_for(agent.ainvoke(state, config=config), timeout=timeout)
        response = result["messages"][-1]
        if not isinstance(response, AIMessage):
            raise ValueError("首次决策未返回 AIMessage。")

        calls = response.tool_calls
        action = "direct_answer"
        if calls:
            action = "tool"
            if any(call["name"] == "ask_clarification" for call in calls):
                action = "clarification"
        # 先保存决策，后续读取暂停位置或校验失败时，也保留已返回的工具调用。
        record["actual"] = {
            "action": action,
            "content": response.content,
            "tool_calls": calls,
            "invalid_tool_calls": response.invalid_tool_calls,
            "next_nodes": None,
        }
        snapshot = await agent.aget_state(config)
        record["actual"]["next_nodes"] = list(snapshot.next)
        # 每个工具调用对应一个待执行任务，多次调用可产生多个 tools 暂停位置。
        if calls and (not snapshot.next or any(node != "tools" for node in snapshot.next)):
            raise ValueError(f"模型请求调用工具，但待执行节点为 {list(snapshot.next)}，预期为一个或多个 tools 节点。")
        record["status"] = "completed"
    except Exception as exc:
        # 一题执行失败单独记录，不把失败伪装成直接回答；继续采集其余题。
        record["error"] = {"type": type(exc).__name__, "message": str(exc)}
    record["duration_seconds"] = round(time.perf_counter() - started, 3)
    record["model_requests"] = evidence.requests
    record["model_responses"] = evidence.responses
    return record


def save_report(path: Path, report: dict) -> None:
    """先写临时文件再替换，写入中断时保留上一次的完整结果。"""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


async def run_dataset(dataset: dict, *, model, app_config, output_dir: Path, timeout: float = 60) -> dict:
    """顺序执行，完成一题就写一次结果，后续中断不会丢掉已完成的题。"""
    output_dir.mkdir(parents=True, exist_ok=False)
    report = {
        "dataset_name": dataset["name"], "dataset": dataset,
        "mode": "first_decision", "model": model.model_name,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "memory": "empty; writer removed",
        "enabled_middlewares": {
            "dynamic_context": app_config.memory.enabled,
            "summarization": app_config.summarization.enabled,
            "artifact_capture": app_config.tool_artifacts.enabled,
        },
        "results": [],
    }
    path = output_dir / "results.json"
    save_report(path, report)
    for case in dataset["cases"]:
        record = await run_case(case, model=model, app_config=app_config, timeout=timeout)
        report["results"].append(record)
        save_report(path, report)
        calls = (record["actual"] or {}).get("tool_calls", [])
        print(f"{record['id']}: {record['status']} {[call['name'] for call in calls]}", flush=True)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--version", required=True, help="手动指定本次评测版本，如 v1、v2")
    parser.add_argument("--model", help="config.yaml 中的模型名，默认使用第一个模型")
    parser.add_argument("--case-id", help="只执行指定用例")
    parser.add_argument("--timeout", type=float, default=60, help="每条用例总超时秒数")
    parser.add_argument("--output-dir", type=Path, help="自定义本次结果目录，不覆盖已有目录；默认按用例集文件名分类")
    args = parser.parse_args()
    if not args.version.strip() or "/" in args.version or "\\" in args.version:
        parser.error("--version 必须非空，且不能包含路径分隔符 / 或 \\。")
    if args.timeout <= 0:
        parser.error("--timeout 必须大于0。")
    dataset = load_dataset(args.dataset)
    if args.case_id:
        dataset["cases"] = [case for case in dataset["cases"] if case["id"] == args.case_id]
        if not dataset["cases"]:
            parser.error("--case-id 不在用例集中。")
    app_config = get_app_config()
    # 明确不重试模型请求，避免一次执行暗中变成多次试答。
    model = create_chat_model(name=args.model, app_config=app_config, attach_tracing=False, max_retries=0)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_name = f"{args.version}_{model.model_name}_{timestamp}-{uuid4().hex[:8]}"
    output_root = HERE.parents[1] / "artifacts" / "evals" / "intent"
    output_dir = args.output_dir or output_root / args.dataset.stem / run_name
    report = asyncio.run(run_dataset(dataset, model=model, app_config=app_config, output_dir=output_dir, timeout=args.timeout))
    errors = sum(result["status"] == "error" for result in report["results"])
    print(f"执行结束：{len(report['results'])} 条，执行错误 {errors} 条。结果：{output_dir / 'results.json'}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
