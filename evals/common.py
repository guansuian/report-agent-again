"""固定工具结果评测共用的题面校验、消息组装、模型请求与结果保存。"""

import asyncio
import json
import re
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage


def redact(value, secrets=()):
    """递归脱敏，包括异常字符串里可能出现的已知凭据。"""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if re.search(r"api.?key|password|secret|authorization|access_token|refresh_token", key, re.I):
                result[key] = "[REDACTED]"
            else:
                result[key] = redact(item, secrets)
        return result
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        value = re.sub(r"Bearer\s+[^\s\"']+", "Bearer [REDACTED]", value, flags=re.I)
    return value


def save_json(path: Path, value, secrets=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(redact(value, secrets), ensure_ascii=False, indent=2, allow_nan=False)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(text + "\n", encoding="utf-8")
    temporary.replace(path)


def exception_chain(exc):
    parts = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(f"{type(exc).__name__}: {exc}")
        exc = exc.__cause__ or exc.__context__
    return " <- ".join(parts)


async def request_model(model, messages, *, timeout, parse=None, max_attempts=3):
    """首次请求加最多两次异常重试；模型真实回答的通过/失败不触发重试。"""
    attempts = []
    for number in range(1, max_attempts + 1):
        attempt = {"attempt": number, "response": None, "error": ""}
        attempts.append(attempt)
        try:
            response = await asyncio.wait_for(model.ainvoke(messages), timeout=timeout)
            attempt["response"] = response.model_dump(mode="json")
            value = parse(response.text) if parse is not None else response.text
            return {"status": "completed", "value": value, "attempts": attempts, "error": ""}
        except Exception as exc:
            attempt["error"] = exception_chain(exc)
    return {"status": "error", "value": None, "attempts": attempts, "error": attempts[-1]["error"]}


def percentage(count, total):
    return round(count / total * 100, 2) if total else None


def check_turn(turn, schemas, label, *, history=False):
    fields = {"user_input", "model_tool_call", "tool_execution"}
    if history:
        fields.add("model_response")
    else:
        fields.update({"history", "followup_mocks"})
    if set(turn) != fields:
        raise ValueError(f"{label}: 题面字段不符合当前协议。")
    if not isinstance(turn["user_input"], str) or not turn["user_input"].strip():
        raise ValueError(f"{label}: 用户输入不能为空。")
    calls, executions = turn["model_tool_call"], turn["tool_execution"]
    if not isinstance(calls, list) or not calls or not isinstance(executions, list) or len(calls) != len(executions):
        raise ValueError(f"{label}: 工具调用和返回必须是等长非空列表。")
    for call, execution in zip(calls, executions):
        if set(call) != {"tool_name", "arguments"} or call["tool_name"] not in schemas:
            raise ValueError(f"{label}: 工具名或字段错误。")
        schemas[call["tool_name"]].model_validate(call["arguments"])
        if set(execution) != {"status", "raw_result"} or execution["status"] not in {"success", "error"}:
            raise ValueError(f"{label}: 工具结果字段或状态错误。")
        raw = execution["raw_result"]
        if execution["status"] == "error" and (not isinstance(raw, str) or not raw.strip()):
            raise ValueError(f"{label}: 错误结果应保留原始错误文本。")
        if execution["status"] == "success" and not isinstance(raw, dict):
            raise ValueError(f"{label}: 当前业务工具的成功内容应为 JSON 对象。")
    if history:
        if not isinstance(turn["model_response"], str) or not turn["model_response"].strip():
            raise ValueError(f"{label}: 历史回复不能为空。")
    else:
        if turn["followup_mocks"] != [] or not isinstance(turn["history"], list):
            raise ValueError(f"{label}: 当前协议不开放后续查询，history 必须为列表。")
        for old in turn["history"]:
            check_turn(old, schemas, label + "历史", history=True)


def select_batch(datasets, batch):
    if batch is None:
        return datasets
    selected = {}
    for layer, dataset in datasets.items():
        cases = [case for case in dataset["cases"] if case["batch"] == batch]
        if cases:
            selected[layer] = {**dataset, "cases": cases}
    if not selected:
        raise ValueError(f"批次 {batch} 没有题目。")
    return selected


def build_messages(question, system_prompt):
    messages = [SystemMessage(content=system_prompt)]
    turns = [*question["history"], question]
    for turn_index, turn in enumerate(turns):
        messages.append(HumanMessage(content=turn["user_input"]))
        calls = []
        for index, call in enumerate(turn["model_tool_call"]):
            calls.append({"id": f"call-{turn_index}-{index}", "name": call["tool_name"], "args": call["arguments"]})
        messages.append(AIMessage(content="", tool_calls=calls))
        for call, execution in zip(calls, turn["tool_execution"]):
            raw = execution["raw_result"]
            content = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, allow_nan=False)
            messages.append(ToolMessage(content=content, tool_call_id=call["id"], name=call["name"], status=execution["status"]))
        if turn_index < len(turns) - 1:
            messages.append(AIMessage(content=turn["model_response"]))
    return messages


async def execute_case(case, model, system_prompt, timeout, max_attempts=3):
    messages = build_messages(case["question"], system_prompt)
    result = await request_model(model, messages, timeout=timeout, max_attempts=max_attempts)
    return {"id": case["id"], "category": case["category"], "batch": case["batch"],
            "case_snapshot": case, "execution_status": result["status"],
            "model_response": result["value"], "error_msg": result["error"],
            "model_messages": [message.model_dump(mode="json") for message in messages],
            "attempts": result["attempts"]}
