"""只读取一次运行的快照、答卷和判分，离线生成统计与报告。"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.common import percentage, save_json
from evals.data_faithfulness.grader import ERROR_TYPES, NO_CONTENT, PENDING, validate_grade


def outcome(record):
    if record["judge_status"] == "skipped":
        return "执行异常"
    if record["judge_status"] == "judge_error":
        return "裁判异常"
    grade = record["grade"]
    if grade["passed"] is None:
        return grade["reason"].partition("：")[0]
    return "通过" if grade["passed"] else "不通过"


def metrics(records):
    groups = {name: [] for name in ("通过", "不通过", NO_CONTENT, PENDING, "执行异常", "裁判异常")}
    errors = dict.fromkeys(ERROR_TYPES, 0)
    for record in records:
        result = outcome(record)
        groups[result].append(record["id"])
        if result == "不通过":
            for error in record["grade"]["errors"]:
                errors[error] += 1
    passed = len(groups["通过"])
    failed = len(groups["不通过"])
    valid = passed + failed
    return {
        "total_cases": len(records), "valid_cases": valid, "passed": passed, "failed": failed,
        "pass_rate_percent": percentage(passed, valid),
        "evaluable_coverage_percent": percentage(valid, len(records)),
        "failed_ids": groups["不通过"], "error_counts": errors,
        "no_content_ids": groups[NO_CONTENT], "pending_review_ids": groups[PENDING],
        "execution_error_ids": groups["执行异常"], "judge_error_ids": groups["裁判异常"],
    }


def read_layer(path):
    answers = json.loads((path / "results.json").read_text())["results"]
    records = json.loads((path / "graded_results.json").read_text())["results"]
    if not answers or len(answers) != len(records):
        raise ValueError(f"{path.name} 没有答卷或答卷与判分数量不符。")
    for answer, record in zip(answers, records):
        case = answer["case_snapshot"]
        for key in ("id", "category", "batch"):
            if case[key] != answer[key] or case[key] != record[key]:
                raise ValueError(f"题目、答卷与判分的 {key} 不一致。")
        status = (answer["execution_status"], record["judge_status"])
        if status == ("completed", "completed"):
            validate_grade(record["grade"], case["id"], answer["model_response"])
        elif status not in {("error", "skipped"), ("completed", "judge_error")} or record["grade"] is not None:
            raise ValueError(f"{case['id']} 的执行与判分状态不一致。")
        if status[0] == "error":
            record["error"] = answer["error_msg"]
    return records


def rate(value):
    return "无法计算" if value is None else f"{value:.2f}%"


def report(summary, records):
    lines = ["# 数据忠实度评测", "", "| 场景 | 通过 | 未通过 | 有效 | 选中 | 通过率 | 可评覆盖率 |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    totals = summary["metrics"]
    for name, data in {**summary["category_metrics"], "总体": totals}.items():
        lines.append(f"| {name} | {data['passed']} | {data['failed']} | {data['valid_cases']} | "
                     f"{data['total_cases']} | {rate(data['pass_rate_percent'])} | "
                     f"{rate(data['evaluable_coverage_percent'])} |")
    lines += ["", "## 实际错误类型", "", "同一题可以涉及多种错误，整题只计一次成败。", ""]
    for name, count in totals["error_counts"].items():
        lines.append(f"- {name} {count} 题")
    lines += ["", "## 逐题判定", ""]
    for row in records:
        grade = row["grade"]
        label = outcome(row)
        if grade and grade["errors"]:
            label += " · " + "、".join(grade["errors"])
        reason = grade["reason"] if grade else row["error"]
        lines.append(f"- `{row['id']}` **{label}**　{reason}")
    return "\n".join(lines) + "\n"


def refresh_run(directory):
    path = directory / "summary.json"
    summary = json.loads(path.read_text())
    if summary["status"] != "completed":
        raise ValueError("运行尚未完整结束，不汇总部分答卷。")
    layers = {name: read_layer(directory / name) for name in summary["layers"]}
    records = [row for rows in layers.values() for row in rows]
    ids = [row["id"] for row in records]
    if ids != summary["selected_case_ids"] or len(ids) != len(set(ids)):
        raise ValueError("题号与选题不符或重复。")

    summary["metrics"] = metrics(records)
    summary["category_metrics"] = {}
    for name, rows in layers.items():
        counts = metrics(rows)
        summary["category_metrics"][rows[0]["category"]] = counts
        save_json(directory / name / "metrics.json", counts)
    summary["batch_metrics"] = {}
    for batch in sorted({row["batch"] for row in records}):
        summary["batch_metrics"][str(batch)] = metrics([row for row in records if row["batch"] == batch])
    save_json(path, summary)
    (directory / "REPORT.md").write_text(report(summary, records), encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(refresh_run(args.run_dir)["metrics"], ensure_ascii=False, indent=2))
