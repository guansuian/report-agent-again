"""离线判定首次行动与工具选择，不检查参数值、不调用模型。

参考 DeerFlow benchmark 的 grading.py：判分与执行分离，每个结论附理由。
输入是 runner 的完整 results.json，输出是保持固定七个字段的 JSON 数组。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ACTIONS = {"tool", "clarification", "direct_answer"}


def has_text(content) -> bool:
    """直接回答需要可见文字，只有思考块或空内容不能算回答。"""
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and bool(block["text"].strip())
            for block in content
        )
    return False


def grade_case(record: dict) -> dict:
    """只判断本题最终决策；原始模型输出不参与主判分。"""
    expected = record["expected"]
    expected_action = expected["action"]
    if expected_action not in ACTIONS:
        raise ValueError(f"{record['id']}: 不支持的期望行动 {expected_action!r}。")
    actual = record.get("actual")
    result = {
        "id": record["id"],
        "verdict": "not_evaluable",
        "expected_action": expected_action,
        "actual_action": actual.get("action") if isinstance(actual, dict) else None,
        "actual_tools": [],
        "reasons": [],
    }
    reasons = result["reasons"]

    # 1. 执行失败或证据缺失不算模型选错，也不能算通过。
    if record.get("status") != "completed" or record.get("error"):
        reasons.append(f"执行未完成或发生错误：{record.get('error') or record.get('status')}。")
        return result
    if not isinstance(actual, dict) or actual.get("action") not in ACTIONS:
        reasons.append("缺少有效的实际行动记录，无法判分。")
        return result
    calls = actual.get("tool_calls")
    if not isinstance(calls, list) or any(
        not isinstance(call, dict) or not isinstance(call.get("name"), str) or not call["name"]
        for call in calls
    ):
        reasons.append("实际工具调用记录缺失或格式错误，无法判分。")
        return result
    names = list(dict.fromkeys(call["name"] for call in calls))
    result["actual_tools"] = names

    # 2. 先检查明确的错误；只使用用例声明的禁止工具，不额外限制辅助调用。
    if actual["action"] != expected_action:
        reasons.append(f"期望行动 {expected_action}，实际行动 {actual['action']}。")
    inferred_action = "direct_answer"
    if names:
        inferred_action = "clarification" if "ask_clarification" in names else "tool"
    if actual["action"] != inferred_action:
        reasons.append("实际行动标签与工具调用记录不一致。")
    if actual.get("invalid_tool_calls"):
        reasons.append("模型返回了无法解析的工具调用，不能算有效决策。")
    forbidden = [name for name in names if name in expected.get("forbidden_tools", [])]
    if forbidden:
        reasons.append(f"调用了禁止工具：{'、'.join(forbidden)}。")

    # 3. 按三种行动各自的规则判断，不核对日期、地区、编码等参数值。
    review = []
    if expected_action == "tool":
        required = expected["required_any_tools"]
        if not required:
            raise ValueError(f"{record['id']}: required_any_tools 不能为空。")
        if not any(name in names for name in required):
            reasons.append(f"期望调用 {' 或 '.join(required)}，实际未调用。")
    elif expected_action == "clarification":
        if "ask_clarification" not in names:
            reasons.append("期望先调用 ask_clarification，实际未调用。")
        else:
            slots = set()
            has_question = False
            for call in calls:
                if call["name"] != "ask_clarification":
                    continue
                args = call.get("args")
                if not isinstance(args, dict):
                    reasons.append("追问参数无法读取，不能确认已提出有效问题。")
                    continue
                has_question = has_question or has_text(args.get("question"))
                fields = args.get("fields") or []
                if not isinstance(fields, list):
                    review.append("追问表单字段格式无法读取，需要人工审核。")
                    continue
                for field in fields:
                    if isinstance(field, dict) and isinstance(field.get("name"), str):
                        slots.add(field["name"])
            missing = [slot for slot in expected["required_slots"] if slot not in slots]
            if missing:
                message = f"追问表单未覆盖 {'、'.join(missing)}。"
                if has_question:
                    # 不用关键词猜测自然语言是否问全，保留给人工审核。
                    review.append(message + "需要人工审核追问文字是否已经覆盖这些信息。")
                else:
                    reasons.append(message + "也没有可审核的追问文字。")
    elif not has_text(actual.get("content")):
        reasons.append("期望直接回答，但没有非空的回答文字。")

    # 明确违反规则优先记 fail；只有没有确定错误时才保留人工审核状态。
    if reasons:
        result["verdict"] = "fail"
        reasons.extend(review)
    elif review:
        reasons.extend(review)
    else:
        result["verdict"] = "pass"
        reasons.append("行动及工具选择符合期望。")
    return result


def grade_report(report: dict) -> list[dict]:
    """按数据集顺序判分，整个用例结果缺失时也输出一条无法判定记录。"""
    records = {}
    for record in report["results"]:
        if record["id"] in records:
            raise ValueError(f"结果中包含重复用例：{record['id']}。")
        records[record["id"]] = record
    cases = report["dataset"]["cases"]
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)) or set(records) - set(ids):
        raise ValueError("数据集包含重复用例，或结果中包含不属于本数据集的用例。")
    grades = []
    for case in cases:
        record = records.get(case["id"])
        if record is None:
            record = {"id": case["id"], "expected": case["expected"], "status": "missing"}
        if record["expected"] != case["expected"]:
            raise ValueError(f"{case['id']}: 结果中的期望与数据集快照不一致。")
        grades.append(grade_case(record))
    return grades


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="runner 生成的 results.json")
    parser.add_argument("--output", type=Path, help="默认保存在输入文件旁的 graded_results.json")
    args = parser.parse_args()
    report = json.loads(args.results.read_text(encoding="utf-8"))
    grades = grade_report(report)
    output = args.output or args.results.with_name("graded_results.json")
    # 每次写入本次判分结果；已有同名判分文件时直接覆盖。
    with output.open("w", encoding="utf-8") as file:
        file.write(json.dumps(grades, ensure_ascii=False, indent=2) + "\n")
    counts = {verdict: sum(grade["verdict"] == verdict for grade in grades)
              for verdict in ("pass", "fail", "not_evaluable")}
    print(f"判分完成：通过 {counts['pass']}，未通过 {counts['fail']}，无法判定 {counts['not_evaluable']}。")
    print(f"结果：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
