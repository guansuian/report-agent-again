"""用模拟模型检查选题、动态并发、判分和汇总。"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.common import build_messages, select_batch
from evals.result_interpretation.grader import validate_grade
from evals.result_interpretation.run import HERE, load_datasets, run_selection
from evals.result_interpretation.summarize import refresh_run


@pytest.fixture
def datasets():
    return select_batch(load_datasets(HERE / "datasets"), 0)


def verdict(case_id, errors=None, evidence=None):
    return dict(id=case_id, passed=not errors, errors=errors or [], evidence=evidence or [], reason="已核对监测数量。")


def simulate(datasets, output, answer, judge, concurrency=2):
    evaluation = dict(system_prompt="生产提示词", judge_prompt="裁判提示词", concurrency=concurrency, timeout=2)
    return asyncio.run(run_selection(datasets, output_dir=output, evaluation=evaluation,
                                    model=Mock(ainvoke=AsyncMock(side_effect=answer)),
                                    judge=Mock(ainvoke=AsyncMock(side_effect=judge)), secrets=["mock-token"]))


@pytest.mark.parametrize("batch", range(8))
def test_fixed_input(batch):
    datasets = select_batch(load_datasets(HERE / "datasets"), batch)
    cases = [case for group in datasets.values() for case in group["cases"]]
    assert len(cases) == len({case["id"] for case in cases}) == 12
    assert all(case["batch"] == batch for case in cases)
    assert all(len(group["cases"]) == 3 for group in datasets.values())
    if batch == 0:
        assert sum(len(case["question"]["tool_execution"]) for case in cases) == 15
    for case in cases:
        q = case["question"]
        messages = build_messages(q, "生产提示词")
        assert [m.type for m in messages[:3]] == ["system", "human", "ai"]
        assert [m.tool_call_id for m in messages[3:]] == [c["id"] for c in messages[2].tool_calls]
        assert [json.loads(m.content) for m in messages[3:]] == [e["raw_result"] for e in q["tool_execution"]]
        assert "required_conclusions" not in str(messages)
    with pytest.raises(ValueError):
        select_batch(datasets, 100)


@pytest.mark.parametrize("history", [False, True])
def test_excluded_tool_cannot_enter_active_cases(datasets, tmp_path, history):
    question = datasets["trend"]["cases"][0]["question"]
    turn = question
    if history:
        turn = {key: question[key] for key in ("user_input", "model_tool_call", "tool_execution")}
        turn["model_response"] = "历史回答"
        question["history"] = [turn]
    turn["model_tool_call"] = [{
        "tool_name": "environment_correlation",
        "arguments": {"start_time": "2026-11-01", "end_time": "2026-11-03", "sensor_type": "temp"},
    }]
    (tmp_path / "trend.json").write_text(json.dumps(datasets["trend"]))
    with pytest.raises(ValueError, match="工具名"):
        load_datasets(tmp_path)


@pytest.mark.parametrize("change", ["duplicate", "criteria", "tool"])
def test_invalid_cases(datasets, tmp_path, change):
    case = datasets["trend"]["cases"][1]
    if change == "duplicate":
        case["id"] = datasets["trend"]["cases"][0]["id"]
    elif change == "criteria":
        case["scoring_criteria"]["evidence"] = []
    else:
        case["question"]["model_tool_call"][0]["arguments"]["time_unit"] = "invalid"
    (tmp_path / "trend.json").write_text(json.dumps(datasets["trend"]))
    with pytest.raises(ValueError):
        load_datasets(tmp_path)


@pytest.mark.parametrize("change", [
    {"id": "错题号"}, {"passed": 1}, {"passed": False},
    {"errors": ["判断错误"]}, {"passed": False, "errors": ["其他"]},
    {"passed": False, "errors": ["判断错误"], "evidence": ["未说过的话"]},
    {"reason": "  "},
])
def test_invalid_grade(change):
    grade = verdict("A")
    grade.update(change)
    with pytest.raises(ValueError):
        validate_grade(grade, "A", "先升后降")


def test_dynamic_slots_include_judging_across_categories(datasets, tmp_path):
    selected = {}
    for key in ("trend", "ranking", "share"):
        group = datasets[key]
        selected[key] = dict(group, cases=group["cases"][:1])
    events = []
    third_started = asyncio.Event()
    output = tmp_path / "run"

    async def answer(messages):
        index = sum(e.startswith("答") for e in events) + 1
        events.append(f"答{index}")
        if index == 1:
            await third_started.wait()
        if index == 3:
            third_started.set()
        return AIMessage(content=f"答卷{index}")

    async def judge(messages):
        payload = json.loads(messages[1].content)
        assert set(payload) == {"id", "question", "scoring_criteria", "model_response"}
        index = payload["model_response"][-1]
        events.append("判" + index)
        if index == "2":
            assert (output / "ranking/results.json").exists()
            await asyncio.sleep(0)
            events.append("判完2")
        return AIMessage(content=json.dumps(verdict(payload["id"])))

    summary = simulate(selected, output, answer, judge)
    assert events[:5] == ["答1", "答2", "判2", "判完2", "答3"]
    assert summary["metrics"]["passed"] == 3
    assert summary["batch_metrics"]["0"] == summary["metrics"]
    assert len(summary["category_metrics"]) == 3
    assert refresh_run(output) == summary
    with pytest.raises(FileExistsError):
        simulate(selected, output, answer, judge)


def test_failure_isolation_and_coverage(datasets, tmp_path):
    output = tmp_path / "run"
    first, second, third = datasets["trend"]["cases"]
    failure = verdict(third["id"], ["判断错误", "推断无依据"], ["上升"])
    answers = [TimeoutError("mock-token"), AIMessage(content="先升后降"), AIMessage(content="上升")]
    judges = [AIMessage(content="invalid"), AIMessage(content=json.dumps(failure))]
    summary = simulate({"trend": datasets["trend"]}, output, answers, judges, 1)
    counts = summary["metrics"]
    assert counts["execution_error_ids"] == [first["id"]]
    assert counts["judge_error_ids"] == [second["id"]]
    assert counts["failed_ids"] == [third["id"]]
    assert counts["failed"] == 1 and sum(counts["error_counts"].values()) == 2
    assert counts["pass_rate_percent"] == 0 and counts["evaluable_coverage_percent"] == 33.33
    assert all("mock-token" not in path.read_text() for path in output.rglob("*.json"))
    file = output / "trend/graded_results.json"
    data = json.loads(file.read_text())
    data["results"][0]["id"] = second["id"]
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        refresh_run(output)


def test_blank_answer_and_no_valid_grades(datasets, tmp_path):
    group = datasets["trend"]
    cid = group["cases"][0]["id"]
    selected = {"trend": dict(group, cases=group["cases"][:1])}
    grade = verdict(cid, ["未给出结论"])
    result = simulate(selected, tmp_path / "blank", [AIMessage(content="")], [AIMessage(content=json.dumps(grade))])
    assert result["metrics"]["failed_ids"] == [cid]
    result = simulate(selected, tmp_path / "error", [ConnectionError()], [])
    assert result["metrics"]["pass_rate_percent"] is None
    assert result["metrics"]["evaluable_coverage_percent"] == 0
