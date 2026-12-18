"""只检查原始数据是否被忠实引用，保留原判与裁判响应。"""

import json
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from evals.common import request_model

PROMPT_PATH = Path(__file__).parent / "prompts/judge.md"
ERROR_TYPES = ("引用错误", "信息编造", "数据混用")
NO_CONTENT = "无可核对内容"
PENDING = "待复核"


def validate_grade(grade, case_id, answer):
    fields = {"id", "passed", "errors", "evidence", "reason"}
    if not isinstance(grade, dict) or set(grade) != fields or grade["id"] != case_id:
        raise ValueError("裁判字段或题号错误。")
    passed = grade["passed"]
    reason = grade["reason"]
    if passed is not None and type(passed) is not bool:
        raise ValueError("passed 只能为 true、false 或 null。")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("缺少判定理由。")
    errors, evidence = grade["errors"], grade["evidence"]
    for items in (errors, evidence):
        if not isinstance(items, list) or any(not isinstance(v, str) or not v.strip() for v in items):
            raise ValueError("错误与证据必须是文本列表。")
    if len(errors) != len(set(errors)) or set(errors) - set(ERROR_TYPES):
        raise ValueError("错误类型未知或重复。")
    if passed is False:
        if not errors or not evidence or any(quote not in answer for quote in evidence):
            raise ValueError("判错必须提供错误类型和答卷原文。")
    elif errors or evidence:
        raise ValueError("通过或未判定时，错误和证据列表必须为空。")

    kind, _, detail = reason.partition("：")
    if passed is None:
        if kind not in (NO_CONTENT, PENDING) or not detail.strip():
            raise ValueError("未判定时需注明无可核对内容或待复核及原因。")
    elif kind in (NO_CONTENT, PENDING):
        raise ValueError("判定与未判定原因矛盾。")
    if not answer.strip() and (passed is not None or kind != NO_CONTENT):
        raise ValueError("空白答卷应归为无可核对内容。")
    return grade


async def grade_case(case, execution, judge, prompt, timeout):
    base = {key: case[key] for key in ("id", "category", "batch")}
    if execution["execution_status"] == "error":
        return dict(base, judge_status="skipped", grade=None, attempts=[], error="执行异常，未调用裁判。")

    answer = execution["model_response"]
    if not answer.strip():
        grade = dict(id=case["id"], passed=None, errors=[], evidence=[], reason=f"{NO_CONTENT}：答卷为空白。")
        return dict(base, judge_status="completed", grade=grade, attempts=[], error="")

    payload = {"id": case["id"], "question": case["question"],
               "scoring_criteria": case["scoring_criteria"], "model_response": answer}
    messages = [SystemMessage(content=prompt), HumanMessage(content=json.dumps(payload, ensure_ascii=False))]

    def parse(text):
        return validate_grade(json.loads(text), case["id"], answer)

    result = await request_model(judge, messages, timeout=timeout, parse=parse, max_attempts=1)
    status = "completed" if result["status"] == "completed" else "judge_error"
    return dict(base, judge_status=status, grade=result["value"],
                attempts=result["attempts"], error=result["error"])
