"""读取槽位 graded_results.json，生成 metrics.json，不重新判分。

得分率 = 可评题得分之和 / 可评题满分之和；
可评题目占比 = 可评题数 / 总题数。pass、fail 都是可评题。
参考 DeerFlow benchmark 的 summarize：只汇总已有结果。
"""

from __future__ import annotations

import argparse
import json
import hashlib
import os
from datetime import datetime, timezone
from uuid import uuid4
from pathlib import Path


def percentage(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return round(numerator / denominator * 100, 2)


def count_grades(grades: list[dict]) -> dict:
    counts = {"pass": 0, "fail": 0, "not_evaluable": 0}
    total_score = 0
    evaluable_max_score = 0

    for grade in grades:
        verdict = grade["verdict"]
        counts[verdict] += 1
        if verdict in {"pass", "fail"}:
            # 第一步答错的0分题也要计入，并保留整题满分。
            total_score += grade["score"]
            evaluable_max_score += grade["max_score"]

    total_cases = len(grades)
    evaluable_cases = counts["pass"] + counts["fail"]
    return {
        "total_cases": total_cases,
        "evaluable_cases": evaluable_cases,
        "passed": counts["pass"],
        "failed": counts["fail"],
        "not_evaluable": counts["not_evaluable"],
        "total_score": total_score,
        "evaluable_max_score": evaluable_max_score,
        "score_rate_percent": percentage(total_score, evaluable_max_score),
        "evaluable_coverage_percent": percentage(evaluable_cases, total_cases),
    }


def summarize_grades(report: dict) -> dict:
    """使用整题的最终判分，不重算步骤得分，也不修改输入。"""
    if not isinstance(report, dict) or not isinstance(report.get("results"), list):
        raise ValueError("输入必须是槽位评测的 graded_results.json，包含 results 列表。")

    grades = report["results"]
    seen = set()
    layers = {}
    batches = {}
    for grade in grades:
        case_id = grade.get("id")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
            raise ValueError("用例 id 必须非空且唯一。")
        seen.add(case_id)
        category = grade.get("category")
        if not isinstance(category, str) or not category.strip():
            raise ValueError(f"{case_id}: 缺少 category。")
        batch = grade.get("batch")
        if type(batch) is not int or batch < 0:
            raise ValueError(f"{case_id}: batch 必须是非负整数。")
        batches.setdefault(str(batch), []).append(grade)
        verdict = grade.get("verdict")
        if verdict not in {"pass", "fail", "not_evaluable"}:
            raise ValueError(f"{case_id}: 无效的整题判分 {verdict!r}。")
        score = grade.get("score")
        maximum = grade.get("max_score")
        if type(maximum) is not int or maximum < 1:
            raise ValueError(f"{case_id}: max_score 必须为正整数。")
        if verdict == "not_evaluable":
            if score is not None:
                raise ValueError(f"{case_id}: 无法评估的整题 score 应为 null。")
        else:
            if type(score) is not int or not 0 <= score <= maximum:
                raise ValueError(f"{case_id}: score 必须是0到满分之间的整数。")
            if (verdict == "pass") != (score == maximum):
                raise ValueError(f"{case_id}: 整题判分与得分不一致。")

        # 例如“基础参数提取-时间与粒度”归入“基础参数提取”这一层。
        layer = category.split("-", 1)[0]
        layers.setdefault(layer, []).append(grade)

    metrics = {"version": report["version"], "model": report["model"],
               "judge_model": report["judge_model"]}
    metrics.update(count_grades(grades))
    metrics["by_layer"] = {}
    for layer, items in layers.items():
        metrics["by_layer"][layer] = count_grades(items)
    metrics["by_batch"] = {batch: count_grades(items) for batch, items in batches.items()}
    metrics["failed_cases"] = [grade for grade in grades if grade["verdict"] == "fail"]
    metrics["not_evaluable_cases"] = [grade for grade in grades if grade["verdict"] == "not_evaluable"]
    return metrics


def value_hash(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def summarize_batches(grades: list[dict], catalog: list[dict], layers: list[str]) -> dict:
    """累计只使用选中的结果；另外列出尚缺哪些题，避免把部分成绩当成全量。"""
    scope = [item for item in catalog if item["layer"] in layers]
    known = {item["id"]: item for item in scope}
    seen = set()
    for grade in grades:
        case_id = grade["id"]
        if case_id in seen or case_id not in known:
            raise ValueError(f"重复或不属于本次范围的用例：{case_id}")
        if grade["batch"] != known[case_id]["batch"] or grade["category"] != known[case_id]["category"]:
            raise ValueError(f"批次或类别与快照不一致：{case_id}")
        seen.add(case_id)

    def coverage(items, expected):
        counts = count_grades(items)
        missing = sorted({item["id"] for item in expected} - {item["id"] for item in items})
        return {**counts, "expected_cases": len(expected), "complete": not missing, "missing_case_ids": missing}

    result = {"overall": count_grades(grades), "by_layer": {}, "by_batch": {}, "cumulative": {}}
    for layer in layers:
        items = [grade for grade in grades if known[grade["id"]]["layer"] == layer]
        result["by_layer"][layer] = count_grades(items)
    for batch in sorted({grade["batch"] for grade in grades}):
        items = [grade for grade in grades if grade["batch"] == batch]
        expected = [item for item in scope if item["batch"] == batch]
        result["by_batch"][str(batch)] = coverage(items, expected)
        items = [grade for grade in grades if grade["batch"] <= batch]
        expected = [item for item in scope if item["batch"] <= batch]
        result["cumulative"][str(batch)] = coverage(items, expected)
    return result


def read_run(directory: Path):
    """只读取新流程的完整运行目录；逐题核对原始快照与判分，不调用模型。"""
    summary = read_json(directory / "summary.json")
    if summary.get("format") != "slots-batches-v1" or summary.get("status") != "completed":
        raise ValueError(f"需要新流程中已完成的运行目录：{directory}")
    catalog = {item["id"]: item for item in summary["catalog"]}
    if len(catalog) != len(summary["catalog"]):
        raise ValueError("运行题库快照存在重复 ID。")
    records = {}
    for layer in summary["layers"]:
        folder = directory / layer
        raw = read_json(folder / "results.json")
        graded = read_json(folder / "graded_results.json")
        # 格式及计分沿用单类汇总检查，避免另写一套评分规则。
        summarize_grades(graded)
        if raw["evaluation"] != summary["evaluation"]:
            raise ValueError(f"执行条件与运行记录不一致：{folder}")
        if raw["model"] != graded["model"] or raw["version"] != graded["version"]:
            raise ValueError(f"原始记录与判分的模型或版本不一致：{folder}")
        for key in ["model", "judge_model", "judge_prompt"]:
            if graded[key] != summary["evaluation"][key]:
                raise ValueError(f"判分条件已变化，不能混入原运行汇总：{folder} ({key})")
        cases = {case["id"]: case for case in raw["dataset"]["cases"]}
        originals = {record["id"]: record for record in raw["results"]}
        grades = {grade["id"]: grade for grade in graded["results"]}
        if (len(cases) != len(raw["dataset"]["cases"]) or len(originals) != len(raw["results"])
                or set(cases) != set(originals) or set(cases) != set(grades)):
            raise ValueError(f"用例、原始记录和判分的 ID 不一致：{folder}")
        for case_id, case in cases.items():
            if case_id in records or case_id not in catalog:
                raise ValueError(f"重复或未登记的用例：{case_id}")
            item = catalog[case_id]
            grade = grades[case_id]
            original = originals[case_id]
            if item["layer"] != layer or item["case_sha256"] != value_hash(case):
                raise ValueError(f"用例内容与运行快照不一致：{case_id}")
            if any(record["batch"] != case["batch"] or record["category"] != case["category"]
                   for record in [item, grade, original]):
                raise ValueError(f"用例批次或类别不一致：{case_id}")
            if len(case["steps"]) != len(original["steps"]) or grade["max_score"] != len(case["steps"]):
                raise ValueError(f"步骤数量不一致：{case_id}")
            if len(grade["steps"]) != len(case["steps"]):
                raise ValueError(f"判分步骤数量不一致：{case_id}")
            blocked = False
            earned = 0
            for index, (spec, actual, step_grade) in enumerate(zip(case["steps"], original["steps"], grade["steps"]), 1):
                if actual["input"] != spec["input"] or actual["step"] != index or step_grade["step"] != index:
                    raise ValueError(f"原始步骤与用例不一致：{case_id}")
                verdict = step_grade["verdict"]
                if blocked and verdict != "not_run":
                    raise ValueError(f"前置失败后仍然计分：{case_id}")
                score = {"pass": 1, "fail": 0, "not_run": None, "not_evaluable": None}.get(verdict)
                if verdict not in {"pass", "fail", "not_run", "not_evaluable"} or step_grade["score"] != score:
                    raise ValueError(f"步骤分数无效：{case_id}")
                if verdict == "pass" and (actual["status"] != "completed" or actual.get("error") or not actual.get("actual")):
                    raise ValueError(f"没有完整原始回答却判通过：{case_id}")
                earned += score or 0
                blocked = verdict != "pass"
            verdicts = [step["verdict"] for step in grade["steps"]]
            verdict = "fail" if "fail" in verdicts else "pass" if all(v == "pass" for v in verdicts) else "not_evaluable"
            if grade["verdict"] != verdict or grade["score"] != (None if verdict == "not_evaluable" else earned):
                raise ValueError(f"步骤与整题成绩不一致：{case_id}")
            records[case_id] = {"grade": grade, "layer": layer, "run": directory,
                                "raw_path": folder / "results.json", "grade_path": folder / "graded_results.json"}
    if set(records) != set(summary["selected_case_ids"]) or len(records) != len(summary["selected_case_ids"]):
        raise ValueError("运行记录缺少选中的用例。")
    return summary, records


def refresh_run(directory: Path):
    summary, records = read_run(directory)
    for layer in summary["layers"]:
        folder = directory / layer
        metrics = summarize_grades(read_json(folder / "graded_results.json"))
        write_json(folder / "metrics.json", metrics)
    grades = [record["grade"] for record in records.values()]
    summary["metrics"] = summarize_batches(grades, summary["catalog"], summary["selection"]["layers"])
    write_json(directory / "summary.json", summary)
    return summary


def merge_runs(directories: list[Path], output: Path, choices: dict[str, str]):
    """明确选择来源；重复题即使成绩相同也必须指定，绝不按分数或时间自动挑选。"""
    directories = [directory.resolve() for directory in directories]
    if not directories or len(directories) != len(set(directories)):
        raise ValueError("请指定不重复的运行目录。")
    candidates = {}
    catalog = {}
    evaluation = None
    layers = set()
    input_hashes = {}
    for directory in directories:
        summary, records = read_run(directory)
        if evaluation is not None and evaluation != summary["evaluation"]:
            raise ValueError("运行的模型、配置、提示词或执行/判分代码不同，不能合并成绩。")
        evaluation = summary["evaluation"]
        layers.update(summary["selection"]["layers"])
        input_hashes[str(directory / "summary.json")] = file_hash(directory / "summary.json")
        for item in summary["catalog"]:
            case_id = item["id"]
            if case_id in catalog and catalog[case_id] != item:
                raise ValueError(f"同一 ID 的用例内容、批次或类别发生变化：{case_id}；请使用一致的用例版本。")
            catalog[case_id] = item
        for case_id, record in records.items():
            candidates.setdefault(case_id, []).append(record)
            for key in ["raw_path", "grade_path"]:
                path = record[key]
                if str(path) not in input_hashes:
                    input_hashes[str(path)] = file_hash(path)
    duplicates = {case_id for case_id, items in candidates.items() if len(items) > 1}
    if set(choices) - duplicates:
        raise ValueError("choices 只能指定本次存在重复的用例 ID。")
    unresolved = duplicates - set(choices)
    if unresolved:
        details = [f"{case_id}: " + ", ".join(str(item['run']) for item in candidates[case_id])
                   for case_id in sorted(unresolved)]
        raise ValueError("存在重复题，请用 --choices 指定每题采用的运行目录：\n" + "\n".join(details))
    selected = []
    for case_id, items in candidates.items():
        if case_id in choices:
            wanted = Path(choices[case_id]).resolve()
            matches = [item for item in items if item["run"] == wanted]
            if not matches:
                raise ValueError(f"指定的运行不包含该题：{case_id}")
            selected.append(matches[0])
        else:
            selected.append(items[0])
    metrics = summarize_batches([item["grade"] for item in selected], list(catalog.values()), sorted(layers))
    output = output.resolve()
    sources = {
        "format": "slots-merged-v1", "created_at": datetime.now(timezone.utc).isoformat(),
        "evaluation": evaluation, "catalog": list(catalog.values()),
        "input_sha256": {os.path.relpath(path, output): digest for path, digest in input_hashes.items()},
        "cases": [{"id": item["grade"]["id"], "batch": item["grade"]["batch"], "layer": item["layer"],
                   "run": os.path.relpath(item["run"], output),
                   "results": os.path.relpath(item["raw_path"], output),
                   "graded_results": os.path.relpath(item["grade_path"], output)} for item in selected],
    }
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "sources.json", sources)
    write_json(output / "metrics.json", metrics)
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser(description="按运行或跨运行汇总槽位成绩，不调用模型。")
    commands = parser.add_subparsers(dest="command", required=True)
    category = commands.add_parser("category", help="重算一个类别的 metrics.json")
    category.add_argument("graded_results", type=Path)
    run = commands.add_parser("run", help="重算一个运行的分类和顶层汇总")
    run.add_argument("directory", type=Path)
    merge = commands.add_parser("merge", help="合并明确指定的运行，不覆盖原始记录")
    merge.add_argument("directories", nargs="+", type=Path)
    merge.add_argument("--choices", type=Path, help="JSON 对象：重复用例 ID → 采用的运行目录")
    merge.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "category":
            metrics = summarize_grades(read_json(args.graded_results))
            output = args.graded_results.with_name("metrics.json")
            write_json(output, metrics)
        elif args.command == "run":
            refresh_run(args.directory)
            output = args.directory / "summary.json"
        else:
            choices = read_json(args.choices) if args.choices else {}
            if not isinstance(choices, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in choices.items()):
                raise ValueError("choices 必须是用例 ID 到运行目录的字符串映射。")
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            root = Path(__file__).resolve().parents[2]
            output = args.output_dir or root / "artifacts/evals/slots/summaries" / f"{timestamp}-{uuid4().hex[:8]}"
            merge_runs(args.directories, output, choices)
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    print(f"汇总完成：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
