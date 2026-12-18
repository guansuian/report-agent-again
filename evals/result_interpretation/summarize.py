"""核对题库快照和裁判原判，按总体、场景和批次统计。离线运行。"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.common import save_json
from evals.result_interpretation.grader import ERROR_TYPES, validate_grade


def percentage(count, total):
    return round(count * 100 / total, 2) if total else None


def metrics(records):
    valid = [r for r in records if r["grade"] is not None]
    failed = [r for r in valid if not r["grade"]["passed"]]
    passed = len(valid) - len(failed)
    return {
        "total_cases": len(records), "valid_cases": len(valid),
        "passed": passed, "failed": len(failed),
        "pass_rate_percent": percentage(passed, len(valid)),
        "evaluable_coverage_percent": percentage(len(valid), len(records)),
        "failed_ids": [r["id"] for r in failed],
        "execution_error_ids": [r["id"] for r in records if r["judge_status"] == "skipped"],
        "judge_error_ids": [r["id"] for r in records if r["judge_status"] == "judge_error"],
        "error_counts": {name: sum(name in r["grade"]["errors"] for r in failed) for name in ERROR_TYPES},
    }


def read_layer(path):
    answers = json.loads((path / "results.json").read_text())["results"]
    grades = json.loads((path / "graded_results.json").read_text())["results"]
    if len(answers) != len(grades):
        raise ValueError("答卷与判分数量不一致。")
    for answer, record in zip(answers, grades):
        case = answer["case_snapshot"]
        for key in ("id", "batch", "category"):
            if case[key] != answer[key] or case[key] != record[key]:
                raise ValueError(f"题目、答卷与判分的 {key} 不一致。")
        status = (answer["execution_status"], record["judge_status"])
        if status == ("completed", "completed"):
            validate_grade(record["grade"], case["id"], answer["model_response"])
        elif status not in {("error", "skipped"), ("completed", "judge_error")} or record["grade"] is not None:
            raise ValueError(f"{case['id']} 的执行与判分状态不一致。")
    return grades


def refresh_run(directory):
    path = directory / "summary.json"
    summary = json.loads(path.read_text())
    by_layer = {layer: read_layer(directory / layer) for layer in summary["layers"]}
    records = [record for group in by_layer.values() for record in group]
    ids = [r["id"] for r in records]
    if ids != summary["selected_case_ids"] or len(ids) != len(set(ids)):
        raise ValueError("运行记录与选题不一致或存在重复题号。")

    summary["metrics"] = metrics(records)
    summary["category_metrics"] = {}
    for layer, rows in by_layer.items():
        counts = metrics(rows)
        summary["category_metrics"][rows[0]["category"]] = counts
        save_json(directory / layer / "metrics.json", counts)
    summary["batch_metrics"] = {}
    for batch in sorted({r["batch"] for r in records}):
        summary["batch_metrics"][str(batch)] = metrics([r for r in records if r["batch"] == batch])
    save_json(path, summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(refresh_run(args.run_dir)["metrics"], ensure_ascii=False, indent=2))
