"""只判结果解读。保留裁判原文和异常，不修改原判。"""

import json
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from evals.common import request_model

PROMPT_PATH = Path(__file__).parent / "prompts/judge.md"
ERROR_TYPES = ("未给出结论", "结论不完整", "判断错误", "推断无依据")


def validate_grade(grade, case_id, answer):
    fields = {"id", "passed", "errors", "evidence", "reason"}
    if not isinstance(grade, dict) or set(grade) != fields:
        raise ValueError("裁判输出字段不完整或多余。")
    if grade["id"] != case_id or type(grade["passed"]) is not bool:
        raise ValueError("裁判题号或判定类型错误。")
    if not isinstance(grade["reason"], str) or not grade["reason"].strip():
        raise ValueError("缺少判定理由。")
    for field in ("errors", "evidence"):
        values = grade[field]
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError(f"{field} 必须是文本列表。")
    errors = grade["errors"]
    if len(set(errors)) != len(errors) or set(errors) - set(ERROR_TYPES):
        raise ValueError("错误类型重复或未知。")
    if grade["passed"] != (not errors) or (grade["passed"] and grade["evidence"]):
        raise ValueError("通过判定与错误或证据矛盾。")
    if any(quote not in answer for quote in grade["evidence"]):
        raise ValueError("证据不是答卷原文。")
    if not answer.strip() and "未给出结论" not in errors:
        raise ValueError("空白答卷的判定与规则矛盾。")
    return grade


async def grade_case(case, execution, judge, prompt, timeout):
    base = {key: case[key] for key in ("id", "category", "batch")}
    if execution["execution_status"] == "error":
        return dict(base, judge_status="skipped", grade=None, attempts=[], error="执行异常，未调用裁判。")

    answer = execution["model_response"]
    payload = {
        "id": case["id"], "question": case["question"],
        "scoring_criteria": case["scoring_criteria"], "model_response": answer,
    }
    messages = [SystemMessage(content=prompt), HumanMessage(content=json.dumps(payload, ensure_ascii=False))]

    def parse(text):
        return validate_grade(json.loads(text), case["id"], answer)

    result = await request_model(judge, messages, timeout=timeout, parse=parse, max_attempts=1)
    status = "completed" if result["status"] == "completed" else "judge_error"
    return dict(base, judge_status=status, grade=result["value"],
                attempts=result["attempts"], error=result["error"])
