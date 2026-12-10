"""汇总 graded_results.json，另存 metrics.json，不重新判分。

参考 DeerFlow benchmark 的 summarize.py：执行、判分和指标汇总各自独立。
accuracy_percent = pass / (pass + fail) × 100；
evaluable_coverage_percent = (pass + fail) / 全部用例 × 100。
两个比率保留两位小数，分母为0时为 null，不当作0%或100%。
not_evaluable_cases 保留全部无法判定项，可能需要修复执行错误或人工审核。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def percentage(numerator: int, denominator: int) -> float | None:
    """使用百分数，返回100表示100%。"""
    if denominator == 0:
        return None
    return round(numerator / denominator * 100, 2)


def summarize_grades(grades: list[dict]) -> dict:
    """核对用例唯一性，计数并保留需要继续处理的完整判分记录。"""
    if not isinstance(grades, list):
        raise ValueError("输入必须是 graded_results.json 的判分数组。")

    counts = {"pass": 0, "fail": 0, "not_evaluable": 0}
    failed_cases = []
    not_evaluable_cases = []
    seen = set()

    for grade in grades:
        if not isinstance(grade, dict):
            raise ValueError("每条判分记录必须是对象。")
        case_id = grade.get("id")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
            raise ValueError("判分记录的 id 必须是非空且唯一的字符串。")
        verdict = grade.get("verdict")
        if not isinstance(verdict, str) or verdict not in counts:
            raise ValueError(f"{case_id}: 不支持的 verdict {verdict!r}。")
        reasons = grade.get("reasons")
        if not isinstance(reasons, list) or not reasons or any(
            not isinstance(reason, str) or not reason.strip() for reason in reasons
        ):
            raise ValueError(f"{case_id}: reasons 必须是非空的文字列表。")

        seen.add(case_id)
        counts[verdict] += 1
        if verdict == "fail":
            failed_cases.append(grade)
        elif verdict == "not_evaluable":
            not_evaluable_cases.append(grade)

    total = len(grades)
    evaluable = counts["pass"] + counts["fail"]
    return {
        "total_cases": total,
        "passed": counts["pass"],
        "failed": counts["fail"],
        "not_evaluable": counts["not_evaluable"],
        "accuracy_percent": percentage(counts["pass"], evaluable),
        "evaluable_coverage_percent": percentage(evaluable, total),
        "failed_cases": failed_cases,
        "not_evaluable_cases": not_evaluable_cases,
    }


def display_percentage(value: float | None) -> str:
    return "无法计算（分母为0）" if value is None else f"{value:.2f}%"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graded_results", type=Path, help="评分器生成的 graded_results.json")
    parser.add_argument("--output", type=Path, help="默认保存在输入文件旁的 metrics.json")
    args = parser.parse_args()

    grades = json.loads(args.graded_results.read_text(encoding="utf-8"))
    metrics = summarize_grades(grades)
    output = args.output or args.graded_results.with_name("metrics.json")
    # 每次写入本次汇总结果；已有同名指标文件时直接覆盖。
    with output.open("w", encoding="utf-8") as file:
        file.write(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")

    print(f"总用例数：{metrics['total_cases']}，通过：{metrics['passed']}，"
          f"未通过：{metrics['failed']}，无法判定：{metrics['not_evaluable']}。")
    print(f"准确率：{display_percentage(metrics['accuracy_percent'])}")
    print(f"可判定覆盖率：{display_percentage(metrics['evaluable_coverage_percent'])}")
    print(f"结果：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
