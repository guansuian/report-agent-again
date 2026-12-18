"""异常处理评测。只评固定工具异常之后的下一条文字回答。"""

import argparse
import asyncio
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from core.agents.lead_agent.prompt import apply_prompt_template
from core.config.app_config import get_app_config
from core.models.factory import create_chat_model
from core.tools import get_available_tools
from evals.common import check_turn, execute_case, save_json, select_batch
from evals.exception_handling.grader import PROMPT_PATH, grade_case
from evals.exception_handling.summarize import LAYERS, refresh_run

MODEL = "deepseek-flash"


def load_datasets(directory):
    schemas = {tool.name: tool.args_schema for tool in get_available_tools()}
    # 当前题面和历史轮次都按评测范围校验。
    schemas.pop("environment_correlation", None)
    datasets = {}
    seen = set()
    for layer, category in LAYERS.items():
        dataset = json.loads((directory / f"{layer}.json").read_text())
        if set(dataset) != {"version", "name", "cases"}:
            raise ValueError(f"{layer} 题库字段错误。")
        if type(dataset["version"]) is not int or dataset["version"] != 1:
            raise ValueError(f"{layer} 题库版本错误。")
        if dataset["name"] != category or not isinstance(dataset["cases"], list) or not dataset["cases"]:
            raise ValueError(f"{layer} 题库结构错误。")
        for case in dataset["cases"]:
            if set(case) != {"id", "batch", "category", "question", "scoring_criteria"}:
                raise ValueError("用例字段错误。")
            case_id = case["id"]
            if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
                raise ValueError("题号必须非空且全局唯一。")
            seen.add(case_id)
            if type(case["batch"]) is not int or case["batch"] < 0 or case["category"] != dataset["name"]:
                raise ValueError(f"{case_id} 批次或类别错误。")
            question = case["question"]
            check_turn(question, schemas, case_id)
            # 只用本轮结果区分全失败与部分失败，历史查询不参与分类。
            statuses = {result["status"] for result in question["tool_execution"]}
            expected = {"success", "error"} if layer == "partial" else {"error"}
            if statuses != expected:
                raise ValueError(f"{case_id} 本轮工具状态与场景不符。")
            criteria = case["scoring_criteria"]
            if set(criteria) != {"evidence", "forbidden_claims"}:
                raise ValueError(f"{case_id} 评分依据字段错误。")
            for name, values in criteria.items():
                if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                    raise ValueError(f"{case_id} 的 {name} 需要非空文本列表。")
        datasets[layer] = dataset
    return datasets


async def run_selection(datasets, *, model, judge, output_dir, evaluation, secrets=()):
    concurrency = evaluation["concurrency"]
    timeout = evaluation["timeout"]
    if concurrency < 1 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("并发数和超时必须为正数。")
    jobs = [(layer, case) for layer, dataset in datasets.items() for case in dataset["cases"]]
    output_dir.mkdir(parents=True, exist_ok=False)
    summary_path = output_dir / "summary.json"
    summary = {
        "status": "running", "started_at": datetime.now(timezone.utc).isoformat(),
        "layers": list(datasets), "selected_case_ids": [case["id"] for _, case in jobs],
        "dataset_versions": {key: group["version"] for key, group in datasets.items()},
        "evaluation": evaluation,
    }
    save_json(summary_path, summary, secrets)
    answers = {}
    grades = {}
    # 全部类别共用名额，保存判分后再让下一题进入。
    slots = asyncio.Semaphore(concurrency)

    def save(layer, filename, records):
        # 各题完成时间不同，按原题序保存，文件内始终保留题号。
        ids = [case["id"] for case in datasets[layer]["cases"]]
        rows = [records[key] for key in ids if key in records]
        save_json(output_dir / layer / filename, {"results": rows}, secrets)

    async def run_one(layer, case):
        case_id = case["id"]
        async with slots:
            answer = await execute_case(case, model, evaluation["system_prompt"], timeout, max_attempts=1)
            answers[case_id] = answer
            save(layer, "results.json", answers)
            grade = await grade_case(case, answer, judge, evaluation["judge_prompt"], timeout)
            grades[case_id] = grade
            save(layer, "graded_results.json", grades)
            print(f"{len(grades)}/{len(jobs)} {case_id} {grade['judge_status']}", flush=True)

    try:
        await asyncio.gather(*(run_one(layer, case) for layer, case in jobs))
    except BaseException:
        summary["status"] = "interrupted"
        save_json(summary_path, summary, secrets)
        raise
    summary["status"] = "completed"
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    save_json(summary_path, summary, secrets)
    return refresh_run(output_dir)


def source_hashes():
    core = ROOT / "backend/packages/harness/core"
    sources = list(HERE.glob("*.py")) + list((HERE / "datasets").glob("*.json"))
    sources += [PROMPT_PATH, HERE.parent / "common.py",
                core / "models/factory.py", core / "agents/lead_agent/prompt.py",
                core / "agents/middlewares/tool_error_handling_middleware.py"]
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, required=True, help="只执行指定批次")
    parser.add_argument("--category", choices=LAYERS)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--check-only", action="store_true", help="只校验题库，不创建模型或运行目录")
    args = parser.parse_args()
    if args.batch < 0:
        parser.error("批次不能为负数。")
    if args.concurrency < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("并发数和超时必须为正数。")
    datasets = load_datasets(HERE / "datasets")
    if args.category:
        datasets = {args.category: datasets[args.category]}
    try:
        datasets = select_batch(datasets, args.batch)
    except ValueError as error:
        parser.error(str(error))
    counts = {d["name"]: len(d["cases"]) for d in datasets.values()}
    total = sum(counts.values())
    print(f"批次 {args.batch}，共 {total} 题，{counts}", flush=True)
    judge_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    if not judge_prompt.strip():
        raise ValueError("裁判提示词不能为空。")
    if args.check_only:
        return 0

    if args.output_dir and args.output_dir.exists():
        parser.error("输出目录已存在，请指定新目录。")
    config = get_app_config()
    profile = config.get_model_config(MODEL)
    if profile is None:
        parser.error(f"项目中没有配置模型 {MODEL}。")
    options = {"extra_body": {"thinking": {"type": "disabled"}}, "max_retries": 0, "timeout": args.timeout}
    model = create_chat_model(MODEL, app_config=config, attach_tracing=False, **options)
    judge = create_chat_model(MODEL, app_config=config, attach_tracing=False, temperature=0, **options)
    evaluation = {
        "model": MODEL, "judge_model": MODEL, "provider": profile.provider,
        "model_options": {**options, "temperature": "provider_default"},
        "judge_options": {**options, "temperature": 0},
        "system_prompt": apply_prompt_template(), "judge_prompt": judge_prompt,
        "concurrency": args.concurrency, "timeout": args.timeout, "max_attempts": 1,
        "batch": args.batch, "execution_mode": "fixed_tool_results_then_text_no_bound_tools",
        "threshold": None, "source_sha256": source_hashes(),
    }
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"batch{args.batch}_{timestamp}_{uuid4().hex[:8]}"
    output = args.output_dir or ROOT / "artifacts/evals/exception_handling/runs" / name
    print(f"结果目录 {output}", flush=True)
    task = run_selection(datasets, model=model, judge=judge, output_dir=output,
                         evaluation=evaluation, secrets=[profile.api_key])
    summary = asyncio.run(task)
    metrics = summary["metrics"]
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return int(metrics["valid_cases"] != total)


if __name__ == "__main__":
    raise SystemExit(main())
