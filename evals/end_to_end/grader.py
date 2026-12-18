"""端到端任务完成度初判。每题只判一次，保留裁判原文和复核依据。"""

import json
from collections import Counter
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from evals.common import percentage, request_model

PROMPT_PATH = Path(__file__).parent / "prompts/judge.md"
CLARIFICATION_PATH = PROMPT_PATH.with_name("clarification.md")
FAILURE_REASONS = {
    "查询条件错误", "必答内容缺失", "数据错误", "结论错误",
    "事实编造", "追问错误", "指令未遵循", "其他",
}


async def check_clarification(turns, step, judge, evaluation):
    """只有预期追问且收到卡片时才审核。不给裁判未来消息、参考答案或工具轨迹。"""
    payload = {"expected_action": step["expected_action"], "turns": []}
    for key in ("user_intent", "required_parameters"):
        if key in step:
            payload[key] = step[key]
    for turn in turns:
        payload["turns"].append({k: turn[k] for k in ("user", "assistant", "clarification", "artifacts")})
    messages = [
        SystemMessage(content=evaluation["clarification_prompt"]),
        HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
    ]

    def parse(text):
        result = json.loads(text)
        if not isinstance(result, dict) or set(result) != {"reasonable", "reason"}:
            raise ValueError("追问审核须返回 reasonable 和 reason")
        if type(result["reasonable"]) is not bool or not isinstance(result["reason"], str) or not result["reason"].strip():
            raise ValueError("追问审核须给出布尔值和非空理由")
        return result

    return await request_model(judge, messages, timeout=evaluation["timeout"], parse=parse, max_attempts=1)


def validate_grade(grade, record):
    fields = {"score", "reason", "failed_turn", "failure_reasons"}
    if not isinstance(grade, dict) or set(grade) != fields:
        raise ValueError("裁判输出必须包含且仅包含四个约定字段。")
    score = grade["score"]
    if type(score) is not int or score not in (0, 1):
        raise ValueError("整题分数必须是整数 0 或 1。")
    if not isinstance(grade["reason"], str) or not grade["reason"].strip():
        raise ValueError("缺少判定理由。")
    reasons = grade["failure_reasons"]
    if not isinstance(reasons, list) or not all(isinstance(r, str) for r in reasons):
        raise ValueError("失败原因必须是文本列表。")
    if len(set(reasons)) != len(reasons) or set(reasons) - FAILURE_REASONS:
        raise ValueError("失败原因重复或未知。")
    turn = grade["failed_turn"]
    if score == 1:
        if turn is not None or reasons:
            raise ValueError("成功题不得含失败轮次或失败原因。")
        # 追问期间没有业务答案是正常的，检查每次结束作答时的文字。
        for item in record["turns"]:
            if item["expected_action"] == "answer" and not item["assistant"].strip():
                raise ValueError("没有文字回答，图表不能代替必答内容。")
    else:
        if not reasons or type(turn) is not int or not 1 <= turn <= len(record["turns"]):
            raise ValueError("失败题必须有失败原因和有效的首次失败轮次。")
    if record["execution_status"] == "rule_violation" and "追问错误" not in reasons:
        raise ValueError("裁判结果与已记录的追问违规矛盾。")
    return grade


async def grade_case(case, record, judge, evaluation):
    result = {"id": case["id"], "mode": case["mode"], "category": case["category"]}
    if record["execution_status"] == "error":
        return dict(result, judge_status="skipped", grade=None, attempts=[], error=record["reason"])

    if record["execution_status"] == "rule_violation":
        # 违规时立即停止，禁止整题裁判用没发出的后续问题补救。
        grade = {"score": 0, "reason": record["reason"], "failed_turn": len(record["turns"]),
                 "failure_reasons": ["追问错误"]}
        return dict(result, judge_status="completed", grade=validate_grade(grade, record), attempts=[], error="")

    # 补充回答从实际对话读取，未发出的后续问题和模拟用户预设值不作为已知条件。
    turns = []
    for number, turn in enumerate(record["turns"], 1):
        turns.append({
            "turn": number, "question_number": turn["question_number"], "expected_action": turn["expected_action"],
            "user": turn["user"], "assistant": turn["assistant"],
            "clarification": turn["clarification"], "artifacts": turn["artifacts"],
            "tool_evidence": turn["tool_evidence"],
        })
    payload = {
        "id": case["id"], "as_of": evaluation["as_of"], "rules": evaluation["rules"],
        "scoring_criteria": case["scoring_criteria"],
        "required": case["required"], "evidence": case["evidence"],
        "execution_status": record["execution_status"], "stop_reason": record["reason"], "turns": turns,
    }
    messages = [
        SystemMessage(content=evaluation["judge_prompt"]),
        HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
    ]

    def parse(text):
        return validate_grade(json.loads(text), record)

    response = await request_model(judge, messages, timeout=evaluation["timeout"], parse=parse, max_attempts=1)
    status = "completed" if response["status"] == "completed" else "judge_error"
    return dict(result, judge_status=status, grade=response["value"],
                attempts=response["attempts"], error=response["error"])


def summarize(grades):
    """按题统计初判。异常单列，失败分类允许重叠，不能用分类合计当失败题数。"""
    metrics = {}
    for mode in ("单轮", "多轮", "总体"):
        selected = [g for g in grades if mode == "总体" or g["mode"] == mode]
        scored = [g["grade"] for g in selected if g["grade"] is not None]
        passed = sum(g["score"] for g in scored)
        metrics[mode] = {
            "total": len(selected), "assessable": len(scored), "passed": passed,
            "failed": len(scored) - passed, "unassessable": len(selected) - len(scored),
            "success_rate_percent": percentage(passed, len(scored)),
        }

    review = []
    counts = Counter()
    unavailable = []
    for row in grades:
        grade = row["grade"]
        if grade is None:
            unavailable.append(row["id"])
        elif grade["score"] == 0:
            counts.update(grade["failure_reasons"])
            review.append({
                "id": row["id"], "answer_path": f"{row['category']}/{row['id']}.json",
                "original_grade": grade, "review_score": None, "review_reason": None,
            })
    metrics["failure_counts"] = dict(counts)
    metrics["unassessable_ids"] = unavailable
    return metrics, review
