"""槽位多轮执行器：记录 results.json，逐步调用独立判分器决定是否继续。

沿用 DeerFlow benchmark 的执行/评分分工，复用本项目 Agent 和中间件。
所有业务工具都在执行前暂停；中间步骤只允许返回用例预置的工具结果。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from core.agents.lead_agent.agent import build_middlewares
from core.agents.lead_agent.prompt import apply_prompt_template
from core.agents.middlewares.dynamic_context_middleware import DynamicContextMiddleware
from core.agents.middlewares.memory_middleware import MemoryMiddleware
from core.agents.thread_state import ThreadState
from core.config.app_config import get_app_config
from core.models.factory import create_chat_model
from core.tools import get_available_tools

# 允许直接运行 python evals/slots/run.py，也让测试使用同一个模块。
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from evals.slots.grader import (
    create_judge, get_tool_schemas, grade_step, judge_metadata, save_json,
    step_context, summarize_case, unrun_step_grade,
)
from evals.slots.summarize import summarize_grades, summarize_batches, value_hash, file_hash

LAYERS = (
    "basic_extraction_cases", "boundary_cases", "clarification_cases",
    "completion_cases", "context_update_cases",
)
DEFAULT_CONCURRENCY = 50


class EmptyEvaluationMemory:
    async def get_context(self, user_id: str, query: str) -> str:
        return ""


class ModelEvidence(AsyncCallbackHandler):
    """保留模型原始输出，方便对照中间件处理后的工具调用。"""

    def __init__(self):
        self.requests = []
        self.responses = []

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        batches = []
        for batch in messages:
            batches.append([message.model_dump(mode="json") for message in batch])
        self.requests.append({"id": str(run_id), "messages": batches})

    async def on_llm_end(self, response, *, run_id, **kwargs):
        messages = []
        for batch in response.generations:
            for generation in batch:
                messages.append(generation.message.model_dump(mode="json"))
        self.responses.append({"id": str(run_id), "messages": messages})


class EvaluationTools(AgentMiddleware):
    """最后一道拦截：绝不调用业务 handler，只返回已经批准的测试内容。"""

    def __init__(self):
        super().__init__()
        self.approved_results = {}

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        if call["name"] == "ask_clarification":
            # 让现有追问中间件构造真实表单 ToolMessage 并结束本轮。
            return await handler(request)
        if call["id"] not in self.approved_results:
            raise RuntimeError("评测禁止执行业务工具，且此调用没有批准的测试结果。")
        return ToolMessage(
            content=self.approved_results.pop(call["id"]),
            tool_call_id=call["id"], name=call["name"],
        )


def load_dataset(path: Path, schemas: dict) -> dict:
    """模型调用前检查用例，旧 history 格式不自动转换。"""
    dataset = json.loads(path.read_text(encoding="utf-8"))
    if dataset.get("version") != 1 or not isinstance(dataset.get("name"), str):
        raise ValueError("用例集需要 version=1 和 name。")
    cases = dataset.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("cases 必须为非空列表。")
    seen = set()
    for case in cases:
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
            raise ValueError("用例 id 必须非空且唯一。")
        seen.add(case_id)
        if not isinstance(case.get("category"), str) or not case["category"].strip():
            raise ValueError(f"{case_id}: 缺少 category。")
        if type(case.get("batch")) is not int or case["batch"] < 0:
            raise ValueError(f"{case_id}: batch 必须是非负整数。")
        if set(case) - {"id", "category", "batch", "steps", "notes", "reference_time"}:
            raise ValueError(f"{case_id}: 只接受 steps 格式，不接受 history 或其他未定义字段。")
        steps = case.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"{case_id}: steps 必须为非空列表。")
        reference = case.get("reference_time")
        if reference:
            fixed = datetime.fromisoformat(reference)
            if fixed.utcoffset() is None:
                raise ValueError(f"{case_id}: reference_time 必须带时区。")
        for index, step in enumerate(steps, 1):
            label = f"{case_id} 第{index}步"
            if not isinstance(step.get("input"), str) or not step["input"].strip():
                raise ValueError(f"{label}: input 必须是非空文字。")
            expected = step.get("expected", {})
            action = expected.get("action")
            name = expected.get("tool")
            if action not in {"tool", "clarification"} or name not in schemas:
                raise ValueError(f"{label}: 行动或工具名无效。")
            if (action == "clarification") != (name == "ask_clarification"):
                raise ValueError(f"{label}: action 与工具名不一致。")
            if "call_count" in expected:
                count = expected["call_count"]
                if type(count) is not int or count < 1:
                    raise ValueError(f"{label}: call_count 必须为正整数。")
            if action == "tool":
                if not isinstance(expected.get("args"), dict) or not expected["args"]:
                    raise ValueError(f"{label}: 缺少非空 expected.args。")
                fields = set(schemas[name].model_fields)
                if set(expected["args"]) - fields or set(expected.get("unset_slots", [])) - fields:
                    raise ValueError(f"{label}: 预期中有工具未定义的参数。")
                if set(expected["args"]) & set(expected.get("unset_slots", [])):
                    raise ValueError(f"{label}: 同一参数不能同时要求填写和清除。")
                if index < len(steps) and not isinstance(step.get("tool_result"), str):
                    raise ValueError(f"{label}: 中间业务查询必须预先提供 tool_result。")
            else:
                slots = expected.get("required_slots")
                if not isinstance(slots, list) or not slots:
                    raise ValueError(f"{label}: 缺少 required_slots。")
                if set(slots) & set(expected.get("forbidden_slots", [])):
                    raise ValueError(f"{label}: 必问与禁止询问的信息冲突。")
    return dataset


def empty_case(case: dict) -> dict:
    steps = []
    for index, step in enumerate(case["steps"], 1):
        steps.append({"step": index, "input": step["input"], "status": "not_run",
                      "actual": None, "error": None, "model_requests": [], "model_responses": []})
    return {"id": case["id"], "category": case["category"], "batch": case["batch"], "status": "not_run",
            "stop_step": None, "steps": steps}


def read_actual(result: dict) -> dict:
    message = result["messages"][-1]
    if not isinstance(message, AIMessage):
        raise ValueError("工具暂停前未返回 AIMessage。")
    action = "direct_answer"
    if message.tool_calls:
        action = "clarification" if any(call["name"] == "ask_clarification" for call in message.tool_calls) else "tool"
    return {"action": action, "content": message.content,
            "tool_calls": list(message.tool_calls), "invalid_tool_calls": list(message.invalid_tool_calls)}


async def run_case(case, record, graded_record, *, model, app_config, schemas, save, judge=None, timeout=120, tools=None):
    evidence = ModelEvidence()
    blocker = EvaluationTools()
    middlewares = build_middlewares(
        app_config, model, memory_manager=EmptyEvaluationMemory(),
        user_id="slots-evaluation", input_messages=[{"role": "user", "content": case["steps"][0]["input"]}],
    )
    middlewares = [item for item in middlewares if not isinstance(item, MemoryMiddleware)]
    if case.get("reference_time"):
        # 固定参考时间替换真实日期提醒，避免两个“今天”同时出现在上下文。
        middlewares = [item for item in middlewares if not isinstance(item, DynamicContextMiddleware)]
    middlewares.insert(-1, blocker)
    agent = create_agent(
        model=model, tools=tools if tools is not None else get_available_tools(app_config=app_config),
        middleware=middlewares, system_prompt=apply_prompt_template(), state_schema=ThreadState,
        checkpointer=InMemorySaver(), interrupt_before=["tools"],
    )
    config = {"configurable": {"thread_id": f"slots-{uuid4().hex}"}, "callbacks": [evidence]}
    record["status"] = "running"
    for index, specification in enumerate(case["steps"]):
        raw = record["steps"][index]
        raw["status"] = "running"
        record["stop_step"] = index + 1
        request_start, response_start = len(evidence.requests), len(evidence.responses)
        started = time.perf_counter()
        deadline = started + timeout

        async def invoke(payload):
            remaining = deadline - time.perf_counter()
            return await asyncio.wait_for(agent.ainvoke(payload, config=config), timeout=remaining)

        def collect_evidence():
            raw["model_requests"] = evidence.requests[request_start:]
            raw["model_responses"] = evidence.responses[response_start:]
            raw["duration_seconds"] = round(time.perf_counter() - started, 3)

        async def check_current_step():
            context = step_context(case, record, index)
            remaining = max(0, deadline - time.perf_counter())
            grade = await grade_step(specification["expected"], raw, schemas,
                                     judge=judge, context=context, timeout=remaining)
            graded_record["steps"][index] = grade
            graded_record.update(summarize_case(case, graded_record["steps"]))
            return grade

        try:
            messages = []
            if index == 0 and case.get("reference_time"):
                messages.append(SystemMessage(content=f"本次查询的固定参考时刻是：{case['reference_time']}。相对日期按此时刻计算。"))
            messages.append(HumanMessage(content=specification["input"]))
            result = await invoke({"messages": messages})
            raw["actual"] = read_actual(result)
            snapshot = await agent.aget_state(config)
            raw["actual"]["next_nodes"] = list(snapshot.next)
            if raw["actual"]["tool_calls"] and (not snapshot.next or any(node != "tools" for node in snapshot.next)):
                raise ValueError("模型请求调用工具，但图没有暂停在 tools 前。")
            raw["status"] = "completed"
            collect_evidence()
            save()  # 先落原始记录，再调用判分器；原始记录中不混入分数。
            grade = await check_current_step()
            if grade["verdict"] != "pass":
                record["stop_reason"] = "step_check_not_passed"
                break

            if index + 1 < len(case["steps"]):
                calls = raw["actual"]["tool_calls"]
                if raw["actual"]["action"] == "tool":
                    blocker.approved_results = {call["id"]: specification["tool_result"] for call in calls}
                    raw["tool_result_used"] = specification["tool_result"]
                # 追问走真实中间件；业务查询只返回上面批准的固定结果。
                result = await invoke(None)
                raw["messages_after"] = [message.model_dump(mode="json") for message in result["messages"]]
                snapshot = await agent.aget_state(config)
                if snapshot.next:
                    # 继续本轮时又申请查询，也属于当前步骤，不能藏进下一步。
                    extra = read_actual(result)
                    raw["continuation_tool_calls"] = extra["tool_calls"]
                    raw["actual"]["tool_calls"] += extra["tool_calls"]
                    raw["actual"]["invalid_tool_calls"] += extra["invalid_tool_calls"]
                    raw["actual"]["next_nodes"] = list(snapshot.next)
                    record["stop_reason"] = "additional_tool_request"
                    # 记录新增了工具请求，只更新本步；不重新检查之前的步骤。
                    await check_current_step()
                    break
            collect_evidence()
            save()
        except asyncio.CancelledError:
            raw.update(status="error", error={"type": "CancelledError", "message": "运行被中断。"})
            record["status"] = "error"
            record["stop_reason"] = "execution_interrupted"
            await check_current_step()
            raise
        except Exception as exc:
            raw.update(status="error", error={"type": type(exc).__name__, "message": str(exc)})
            record["status"] = "error"
            record["stop_reason"] = "execution_error"
            await check_current_step()
            break
        finally:
            collect_evidence()
            save()
    else:
        record["stop_step"] = None
        record["stop_reason"] = "all_steps_finished"
    if record["status"] != "error":
        record["status"] = "completed"
    save()


async def run_dataset(dataset, *, model, model_name, version, app_config, output_dir, evaluation, judge=None, timeout=120, schemas=None, tools=None, semaphore=None, on_case_finished=None, wait_for_batch=None):
    schemas = schemas if schemas is not None else get_tool_schemas()
    needs_judge = any(step["expected"]["action"] == "clarification"
                      for case in dataset["cases"] for step in case["steps"])
    if needs_judge and judge is None:
        raise ValueError("用例包含追问步骤，需要指定判分模型。")
    if semaphore is None:
        semaphore = asyncio.Semaphore(DEFAULT_CONCURRENCY)
    output_dir.mkdir(parents=True, exist_ok=False)
    report = {"version": version, "model": model_name, "mode": "multi_step_slots",
              "started_at": datetime.now(timezone.utc).isoformat(), "dataset": dataset, "evaluation": evaluation,
              "memory": "empty; writer removed", "results": [empty_case(case) for case in dataset["cases"]]}
    case_grades = []
    for case in dataset["cases"]:
        steps = []
        for number in range(1, len(case["steps"]) + 1):
            steps.append(unrun_step_grade(number))
        case_grades.append(summarize_case(case, steps))
    graded_report = {"version": version, "model": model_name,
                     **judge_metadata(judge), "source": "results.json", "results": case_grades}

    def save():
        # 只写已有原始记录和判分，保存文件不会触发重新判分。
        save_json(output_dir / "results.json", report)
        save_json(output_dir / "graded_results.json", graded_report)

    async def execute_case(index, case, record):
        if wait_for_batch is not None:
            await wait_for_batch(case)
        # 一个名额覆盖整道题，包括判分和后续轮次；排队时间不计入每步超时。
        async with semaphore:
            grade = case_grades[index]
            await run_case(case, record, grade, model=model, app_config=app_config, schemas=schemas,
                           save=save, judge=judge, timeout=timeout, tools=tools)
            if on_case_finished is not None:
                on_case_finished(case, grade)

    save()
    tasks = [asyncio.create_task(execute_case(index, case, record))
             for index, (case, record) in enumerate(zip(dataset["cases"], report["results"]))]
    try:
        await asyncio.gather(*tasks)
        if on_case_finished is None:
            for case, grade in zip(dataset["cases"], case_grades):
                print(f"{case['id']}: {grade['verdict']} {grade['score']}/{grade['max_score']}", flush=True)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        save()
    return report


def select_datasets(directory: Path, schemas: dict, *, layers=None, batches=None, case_id=None):
    """先校验完整五类题库，再取类别、批次和 ID 的交集。"""
    datasets = {}
    catalog = {}
    for layer in LAYERS:
        dataset = load_dataset(directory / f"{layer}.json", schemas)
        datasets[layer] = dataset
        for case in dataset["cases"]:
            if case["id"] in catalog:
                raise ValueError(f"跨类别重复 ID：{case['id']}")
            catalog[case["id"]] = {
                "id": case["id"], "layer": layer, "category": case["category"],
                "batch": case["batch"], "case_sha256": value_hash(case),
            }
    selected_layers = list(layers) if layers is not None else list(LAYERS)
    if not selected_layers or set(selected_layers) - set(LAYERS):
        raise ValueError("类别必须来自五类正式用例。")
    available_batches = {item["batch"] for item in catalog.values()}
    selected_batches = list(batches) if batches is not None else sorted(available_batches)
    if not selected_batches or any(type(batch) is not int or batch < 0 for batch in selected_batches):
        raise ValueError("批次必须是非负整数。")
    if set(selected_batches) - available_batches:
        raise ValueError(f"不存在这些批次：{sorted(set(selected_batches) - available_batches)}")
    if case_id is not None and case_id not in catalog:
        raise ValueError(f"用例 ID 不存在：{case_id}")
    selected = {}
    for layer in LAYERS:
        if layer not in selected_layers:
            continue
        cases = [case for case in datasets[layer]["cases"]
                 if case["batch"] in selected_batches and (case_id is None or case["id"] == case_id)]
        if cases:
            selected[layer] = {**datasets[layer], "cases": cases}
    if not selected:
        raise ValueError("类别、批次和 ID 的交集没有题目。")
    selection = {"layers": selected_layers, "batches": sorted(set(selected_batches)), "case_id": case_id}
    return selected, list(catalog.values()), selection


def evaluation_metadata(app_config, model_name, judge, timeout):
    """记录可复核的执行条件；密钥、数据库和业务接口凭据不落盘。"""
    model_names = [model_name]
    if judge is not None:
        model_names.append(judge.model_name)
    profiles = {}
    for name in model_names:
        profile = app_config.get_model_config(name)
        if profile is None:
            raise ValueError(f"模型配置不存在：{name}")
        profiles[name] = profile.model_dump(mode="json", exclude={"api_key"})
    core = ROOT / "backend/packages/harness/core"
    paths = [HERE / "run.py", HERE / "grader.py", HERE / "prompts/clarification_grader.md"]
    paths.extend(sorted(core.rglob("*.py")))
    sources = {str(path.relative_to(ROOT)): file_hash(path) for path in paths}
    return {
        "model": model_name, **judge_metadata(judge), "model_configs": profiles,
        "model_options": {"max_retries": 0},
        "judge_options": {"temperature": 0, "max_retries": 0}, "timeout": timeout,
        "runtime_config": app_config.model_dump(mode="json", exclude={"models", "database", "company"}),
        "source_sha256": sources,
    }


async def run_selection(datasets, catalog, selection, *, evaluation, output_dir, concurrency=DEFAULT_CONCURRENCY, **run_options):
    """一次运行一个目录；分类文件保留原有格式，顶层记录本次选题和汇总。"""
    if concurrency < 1:
        raise ValueError("concurrency 必须大于0。")
    output_dir.mkdir(parents=True, exist_ok=False)
    summary = {
        "format": "slots-batches-v1", "status": "running",
        "version": run_options["version"],
        "started_at": datetime.now(timezone.utc).isoformat(),
        "selection": selection, "catalog": catalog, "evaluation": evaluation,
        "layers": list(datasets), "finished_layers": [],
        "selected_case_ids": [case["id"] for dataset in datasets.values() for case in dataset["cases"]],
    }
    save_json(output_dir / "summary.json", summary)
    grades = []
    reports = []
    semaphore = asyncio.Semaphore(concurrency)
    case_batches = {case_id: index // concurrency for index, case_id in enumerate(summary["selected_case_ids"])}
    batch_events = []
    batch_remaining = []
    for start in range(0, len(case_batches), concurrency):
        batch_events.append(asyncio.Event())
        batch_remaining.append(min(concurrency, len(case_batches) - start))
    batch_events[0].set()
    pending_progress = {}
    next_case_index = 0

    async def wait_for_batch(case):
        batch_index = case_batches[case["id"]]
        await batch_events[batch_index].wait()

    def case_finished(case, grade):
        # 整批题目（含判分和多轮步骤）结束后，再放行下一批。
        batch_index = case_batches[case["id"]]
        batch_remaining[batch_index] -= 1
        if batch_remaining[batch_index] == 0 and batch_index + 1 < len(batch_events):
            batch_events[batch_index + 1].set()
        # 完成顺序可以不同，控制台仍按原分类和题目顺序输出成绩。
        nonlocal next_case_index
        pending_progress[case["id"]] = f"{case['id']}: {grade['verdict']} {grade['score']}/{grade['max_score']}"
        while next_case_index < len(summary["selected_case_ids"]):
            case_id = summary["selected_case_ids"][next_case_index]
            if case_id not in pending_progress:
                break
            print(pending_progress.pop(case_id), flush=True)
            next_case_index += 1

    tasks = []
    for layer, dataset in datasets.items():
        task = asyncio.create_task(run_dataset(
            dataset, output_dir=output_dir / layer, evaluation=evaluation,
            semaphore=semaphore, on_case_finished=case_finished, wait_for_batch=wait_for_batch, **run_options,
        ))
        tasks.append(task)
    try:
        completed_reports = await asyncio.gather(*tasks)
        for layer, report in zip(datasets, completed_reports):
            directory = output_dir / layer
            grading = json.loads((directory / "graded_results.json").read_text())
            save_json(directory / "metrics.json", summarize_grades(grading))
            grades.extend(grading["results"])
            reports.append(report)
            summary["finished_layers"].append(layer)
            summary["metrics"] = summarize_batches(grades, catalog, selection["layers"])
            save_json(output_dir / "summary.json", summary)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        summary["status"] = "interrupted"
        save_json(output_dir / "summary.json", summary)
        raise
    summary["status"] = "completed"
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    save_json(output_dir / "summary.json", summary)
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layers", nargs="+", choices=LAYERS, help="选择类别；省略时选择五类")
    parser.add_argument("--batches", nargs="+", type=int, help="选择批次，如 0 1 2；省略时选择全部")
    parser.add_argument("--version", required=True, help="手动指定本次运行版本")
    parser.add_argument("--model", help="config.yaml 中的模型名")
    parser.add_argument("--judge-model", help="config.yaml 中的判分模型名；包含追问步骤时必填")
    parser.add_argument("--case-id", help="只运行一道题")
    parser.add_argument("--timeout", type=float, default=120, help="每步总超时秒数，包含判分和本轮固定工具结果后的续跑")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY, help="每批同时运行的题数，默认50；整批结束后启动下一批，设为1时串行运行")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if not args.version.strip() or any(character in args.version for character in "/\\"):
        parser.error("version 必须非空，不能包含路径分隔符。")
    if args.timeout <= 0:
        parser.error("timeout 必须大于0。")
    if args.concurrency <= 0:
        parser.error("concurrency 必须大于0。")
    schemas = get_tool_schemas()
    try:
        datasets, catalog, selection = select_datasets(
            HERE / "datasets", schemas, layers=args.layers, batches=args.batches, case_id=args.case_id,
        )
    except ValueError as exc:
        parser.error(str(exc))
    app_config = get_app_config()
    all_cases = [case for dataset in datasets.values() for case in dataset["cases"]]
    judge = create_judge(args.judge_model, {"cases": all_cases}, app_config=app_config)
    model = create_chat_model(args.model, app_config=app_config, attach_tracing=False, max_retries=0)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{args.version}_{model.model_name}_{timestamp}-{uuid4().hex[:8]}"
    output = args.output_dir or ROOT / "artifacts" / "evals" / "slots" / "runs" / name
    evaluation = evaluation_metadata(app_config, model.model_name, judge, args.timeout)
    reports = asyncio.run(run_selection(
        datasets, catalog, selection, evaluation=evaluation,
        model=model, model_name=model.model_name, version=args.version,
        app_config=app_config, output_dir=output, judge=judge, timeout=args.timeout, schemas=schemas,
        concurrency=args.concurrency,
    ))
    print(f"结果目录：{output}")
    return int(any(record["status"] == "error" for report in reports for record in report["results"]))


if __name__ == "__main__":
    raise SystemExit(main())
