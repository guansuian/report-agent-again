"""只判异常后的文字回答。程序校验裁判输出，保留原始响应。"""

import json
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from evals.common import request_model

PROMPT_PATH = Path(__file__).parent / "prompts/judge.md"
ERROR_TYPES = ("异常识别错误", "结果说明错误", "不当表述")


def validate_grade(grade, case_id, answer):
    fields = {"id", "passed", "errors", "evidence", "reason"}
    if not isinstance(grade, dict) or set(grade) != fields or grade["id"] != case_id:
        raise ValueError("裁判字段或题号错误。")
    passed = grade["passed"]
    if passed is not None and type(passed) is not bool:
        raise ValueError("passed 只能为 true、false 或 null。")
    if not isinstance(grade["reason"], str) or not grade["reason"].strip():
        raise ValueError("缺少判定理由。")
    errors = grade["errors"]
    evidence = grade["evidence"]
    for items in (errors, evidence):
        if not isinstance(items, list) or any(not isinstance(v, str) or not v.strip() for v in items):
            raise ValueError("错误与证据必须是文本列表。")
    if len(set(errors)) != len(errors) or set(errors) - set(ERROR_TYPES):
        raise ValueError("错误类型未知或重复。")
    if passed is False:
        if not errors:
            raise ValueError("不通过时必须给出错误类型。")
        # 漏答可能没有原文可摘，已有引文必须逐字出现在答卷中。
        if any(quote not in answer for quote in evidence):
            raise ValueError("引文不是答卷原文。")
        if "不当表述" in errors and not evidence:
            raise ValueError("判定不当表述时必须摘录原文。")
    elif errors or evidence:
        raise ValueError("通过或待复核时错误与证据必须为空。")
    if not answer.strip() and errors != ["异常识别错误"]:
        raise ValueError("空白答卷应判为异常识别错误。")
    return grade


async def grade_case(case, execution, judge, prompt, timeout):
    base = {key: case[key] for key in ("id", "category", "batch")}
    if execution["execution_status"] == "error":
        return dict(base, judge_status="skipped", grade=None, attempts=[], error="未取得答卷。")

    answer = execution["model_response"]
    if not answer.strip():
        grade = dict(id=case["id"], passed=False, errors=["异常识别错误"],
                     evidence=[], reason="答卷为空白，未向用户说明异常。")
        return dict(base, judge_status="completed", grade=grade, attempts=[], error="")

    payload = {
        "id": case["id"], "question": case["question"],
        "scoring_criteria": case["scoring_criteria"], "model_response": answer,
    }
    content = json.dumps(payload, ensure_ascii=False)
    messages = [SystemMessage(content=prompt), HumanMessage(content=content)]

    def parse(text):
        grade = json.loads(text)
        return validate_grade(grade, case["id"], answer)

    result = await request_model(judge, messages, timeout=timeout, parse=parse, max_attempts=1)
    status = "completed" if result["status"] == "completed" else "judge_error"
    return dict(base, judge_status=status, grade=result["value"],
                attempts=result["attempts"], error=result["error"])
