"""槽位判分：供执行器逐步调用，也可读取 results.json 重新判分。

参考 DeerFlow benchmark/context_snapshot/grading.py，将评分规则与运行分开。
追问内容由指定模型判断，业务参数由代码检查；不执行工具、不修改原始记录。
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from core.models.factory import create_chat_model

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "clarification_grader.md"


class ClarificationJudge:
    """只检查追问内容，不绑定业务工具；一次运行使用同一份提示词。"""

    def __init__(self, model, model_name: str):
        self.model = model
        self.model_name = model_name
        self.prompt = PROMPT_PATH.read_text(encoding="utf-8")

    def metadata(self) -> dict:
        return {
            "judge_model": self.model_name,
            "judge_prompt": {
                "path": "evals/slots/prompts/clarification_grader.md",
                "content": self.prompt,
            },
        }

    async def grade(self, expected: dict, actual: dict, context: dict, *, timeout=120) -> dict:
        payload = {"context": context, "expected": expected, "actual": actual}
        messages = [
            SystemMessage(content=self.prompt),
            HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
        ]
        response_text = None
        try:
            response = await asyncio.wait_for(self.model.ainvoke(messages), timeout=timeout)
            response_text = response.text
            value = json.loads(response_text)
            if not isinstance(value, dict) or set(value) != {"verdict", "reasons"}:
                raise ValueError("判分回复必须只包含 verdict 和 reasons。")
            if value["verdict"] not in ("pass", "fail", "not_evaluable"):
                raise ValueError("verdict 只能是 pass、fail 或 not_evaluable。")
            reasons = value["reasons"]
            if not isinstance(reasons, list) or not reasons:
                raise ValueError("reasons 必须是非空字符串列表。")
            if any(not isinstance(reason, str) or not reason.strip() for reason in reasons):
                raise ValueError("reasons 中的每项必须是非空字符串。")
            return {**value, "judge_response": response_text}
        except Exception as exc:
            # 判分服务故障或回复格式错误不能算被测模型答错，也不改用旧规则重判。
            return {
                "verdict": "not_evaluable",
                "reasons": [f"判分未完成：{type(exc).__name__}: {exc}"],
                "judge_response": response_text,
            }


def create_judge(name: str | None, dataset: dict, *, app_config=None):
    needs_judge = any(step["expected"]["action"] == "clarification"
                      for case in dataset["cases"] for step in case["steps"])
    if name is None:
        if needs_judge:
            raise ValueError("用例包含追问步骤，请用 --judge-model 指定判分模型。")
        return None
    model = create_chat_model(name, app_config=app_config, attach_tracing=False,
                              temperature=0, max_retries=0)
    return ClarificationJudge(model, name)


def judge_metadata(judge) -> dict:
    if judge is None:
        return {"judge_model": None, "judge_prompt": None}
    return judge.metadata()


def step_context(case: dict, record: dict, index: int) -> dict:
    """只提供本步已经发生的对话，不泄露后续用户答案或固定工具结果。"""
    return {
        "current_input": case["steps"][index]["input"],
        "model_requests": record["steps"][index]["model_requests"],
        "reference_time": case.get("reference_time"),
        "notes": case.get("notes", ""),
    }


def get_tool_schemas() -> dict:
    """只读取工具定义，schema 校验不会执行业务函数。"""
    from core.tools import get_available_tools

    tools = get_available_tools()
    return {item.name: item.tool_call_schema for item in tools}


def compare_values(expected, actual, path: str, reasons: list[str]) -> None:
    """预期对象可以只列要检查的字段；列表不允许多出轴或区间。"""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            reasons.append(f"{path} 应为对象，实际为 {actual!r}。")
            return
        for key, value in expected.items():
            if key not in actual:
                reasons.append(f"缺少参数 {path}.{key}。")
            else:
                compare_values(value, actual[key], f"{path}.{key}", reasons)
    elif isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            reasons.append(f"{path} 应包含 {len(expected)} 项，实际为 {actual!r}。")
            return
        # 这些是筛选集合；设备先写1还是2不会改变查询，环境轴顺序则保留。
        filter_lists = {"dev_ids", "tenant_ids", "habitat_codes", "mosquito_codes", "sexes"}
        if path.split(".")[-1] in filter_lists:
            if sorted(expected) != sorted(actual):
                reasons.append(f"{path} 期望 {expected!r}，实际 {actual!r}。")
            return
        for index, value in enumerate(expected):
            compare_values(value, actual[index], f"{path}[{index}]", reasons)
    elif expected != actual or isinstance(expected, bool) != isinstance(actual, bool):
        reasons.append(f"{path} 期望 {expected!r}，实际 {actual!r}。")


async def grade_step(expected: dict, record: dict, schemas: dict, *, judge=None, context=None, timeout=120) -> dict:
    """每步只给 1 或 0 分；没有运行或无法判断时不编造分数。"""
    result = {"step": record["step"], "verdict": "not_evaluable", "score": None, "reasons": []}
    if record["status"] == "not_run":
        result.update(verdict="not_run", reasons=["本步骤未执行。"])
        return result
    if record["status"] != "completed" or record.get("error"):
        result["reasons"] = [f"执行未完成：{record.get('error') or record['status']}。"]
        return result
    actual = record.get("actual")
    if not isinstance(actual, dict) or not isinstance(actual.get("tool_calls"), list):
        result["reasons"] = ["缺少可读取的模型输出记录。"]
        return result

    reasons = []
    calls = actual["tool_calls"]
    if actual.get("invalid_tool_calls"):
        reasons.append("模型输出了不能解析的工具调用。")
    if record.get("continuation_tool_calls"):
        reasons.append("本轮提供固定工具结果后，又请求了未准备的额外工具调用。")
    if actual.get("action") != expected["action"]:
        reasons.append(f"期望行动 {expected['action']}，实际 {actual.get('action')}。")
    names = [call.get("name") for call in calls]
    if any(name != expected["tool"] for name in names):
        reasons.append(f"期望工具 {expected['tool']}，实际工具 {names}。")
    matching = [call for call in calls if call.get("name") == expected["tool"]]
    if not matching:
        reasons.append(f"没有调用目标工具 {expected['tool']}。")
    if "call_count" in expected and len(matching) != expected["call_count"]:
        reasons.append(f"目标工具应调用 {expected['call_count']} 次，实际 {len(matching)} 次。")

    for call in matching:
        try:
            arguments = call["args"]
            if not isinstance(arguments, dict):
                raise ValueError("工具参数不是对象")
            schema = schemas[expected["tool"]]
            unknown = set(arguments) - set(schema.model_fields)
            if unknown:
                raise ValueError(f"未定义的参数：{sorted(unknown)}")
            validated = schema.model_validate(arguments)
            values = validated.model_dump(mode="json")
        except (ValueError, TypeError) as exc:
            reasons.append(f"工具参数不符合定义：{exc}")
            continue
        if expected["action"] == "tool":
            compare_values(expected["args"], values, "args", reasons)
            for key in expected.get("unset_slots", []):
                if values.get(key) is not None:
                    reasons.append(f"{key} 不应保留筛选，实际为 {values[key]!r}。")
            if "start_time" in values and "end_time" in values:
                if values["start_time"] > values["end_time"]:
                    reasons.append("开始日期晚于结束日期。")
            if expected["tool"] == "environment_distribution":
                axes = values["axes"]
                if len({axis["sensor_type"] for axis in axes}) != len(axes):
                    reasons.append("同一种环境指标不能重复填写多个轴。")
                if len(axes) == 2 and values["chart_type"] == "pie":
                    reasons.append("两个环境指标不能使用饼图。")

    if reasons:
        result.update(verdict="fail", score=0, reasons=reasons)
    elif expected["action"] == "clarification":
        if judge is None or context is None:
            raise ValueError("追问判分需要指定 judge 和当前对话 context。")
        decision = await judge.grade(expected, actual, context, timeout=timeout)
        result.update(decision)
        result["score"] = {"pass": 1, "fail": 0, "not_evaluable": None}[decision["verdict"]]
    else:
        result.update(verdict="pass", score=1, reasons=["本步检查全部满足。"])
    return result


def unrun_step_grade(number: int, *, blocked: bool = False) -> dict:
    reason = "本步骤未执行。"
    if blocked:
        reason = "前一步未通过，本步骤不再计分；是否实际执行以原始记录为准。"
    return {"step": number, "verdict": "not_run", "score": None, "reasons": [reason]}


def summarize_case(case: dict, step_grades: list[dict]) -> dict:
    """只整理已有判分并加总，不读取参数，也不调用 grade_step。"""
    grades = []
    blocked = False
    for grade in step_grades:
        if blocked:
            grade = unrun_step_grade(grade["step"], blocked=True)
        elif grade["verdict"] == "not_run":
            grade = unrun_step_grade(grade["step"])
        grades.append(grade)
        blocked = grade["verdict"] != "pass"
    if any(item["verdict"] == "fail" for item in grades):
        verdict = "fail"
    elif all(item["verdict"] == "pass" for item in grades):
        verdict = "pass"
    else:
        verdict = "not_evaluable"
    score = None
    if verdict != "not_evaluable":
        score = sum(item["score"] or 0 for item in grades)
    return {"id": case["id"], "category": case["category"], "batch": case["batch"], "verdict": verdict,
            "score": score, "max_score": len(case["steps"]), "steps": grades}


async def grade_case(case: dict, record: dict, schemas: dict, *, judge=None) -> dict:
    """单独重判命令使用；正常执行时直接汇总已经保存的步骤判分。"""
    grades = []
    blocked = False
    for index, step in enumerate(case["steps"], 1):
        if blocked:
            grade = unrun_step_grade(index, blocked=True)
        else:
            context = step_context(case, record, index - 1)
            grade = await grade_step(step["expected"], record["steps"][index - 1], schemas,
                                     judge=judge, context=context)
        grades.append(grade)
        blocked = grade["verdict"] != "pass"
    return summarize_case(case, grades)


async def grade_report(report: dict, schemas: dict, *, judge=None) -> dict:
    records = {record["id"]: record for record in report["results"]}
    if len(records) != len(report["results"]):
        raise ValueError("原始记录包含重复用例编号。")
    cases = report["dataset"]["cases"]
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)) or set(records) != set(ids):
        raise ValueError("原始记录的用例编号与用例集不一致。")
    grades = []
    for case in cases:
        record = records[case["id"]]
        if len(record["steps"]) != len(case["steps"]):
            raise ValueError(f"{case['id']}: 原始记录的步骤数与用例不一致。")
        for index, (specification, raw) in enumerate(zip(case["steps"], record["steps"]), 1):
            if raw["step"] != index or raw["input"] != specification["input"]:
                raise ValueError(f"{case['id']}: 第{index}步的序号或用户输入与用例不一致。")
        grade = await grade_case(case, record, schemas, judge=judge)
        grades.append(grade)
    return {"version": report["version"], "model": report["model"],
            **judge_metadata(judge), "source": "results.json", "results": grades}


def save_json(path: Path, value) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("--judge-model", help="config.yaml 中的判分模型名称；包含追问步骤时必填")
    args = parser.parse_args()
    report = json.loads(args.results.read_text(encoding="utf-8"))
    judge = create_judge(args.judge_model, report["dataset"])
    grades = asyncio.run(grade_report(report, get_tool_schemas(), judge=judge))
    output = args.results.with_name("graded_results.json")
    save_json(output, grades)
    print(f"判分完成：{output}")
    print("只重判已有步骤；追问会调用判分模型，不重新调用被测模型，也不补跑未执行步骤。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
