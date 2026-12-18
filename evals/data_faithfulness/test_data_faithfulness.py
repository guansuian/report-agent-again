"""离线测试。模拟被测模型与裁判，不读取真实模型配置。"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.common import build_messages, select_batch
from evals.data_faithfulness import run
from evals.data_faithfulness.grader import PROMPT_PATH, validate_grade
from evals.data_faithfulness.summarize import refresh_run


@pytest.fixture
def datasets():
    return select_batch(run.load_datasets(run.HERE / "datasets"), 0)


def verdict(case_id, passed=True, errors=(), evidence=(), reason="地址与设备对应。"):
    return dict(id=case_id, passed=passed, errors=list(errors), evidence=list(evidence), reason=reason)


def response(grade):
    return AIMessage(content=json.dumps(grade, ensure_ascii=False))


def simulate(data, output, answers, grades, concurrency=1):
    evaluation = dict(system_prompt="模拟系统", judge_prompt=PROMPT_PATH.read_text(),
                      concurrency=concurrency, timeout=2)
    model = Mock(ainvoke=AsyncMock(side_effect=answers))
    judge = Mock(ainvoke=AsyncMock(side_effect=grades))
    task = run.run_selection(data, model=model, judge=judge, output_dir=output,
                             evaluation=evaluation, secrets=["test-secret"])
    return asyncio.run(task)


def test_batch_and_fixed_turns(datasets):
    cases = [c for group in datasets.values() for c in group["cases"]]
    assert len(cases) == len({c["id"] for c in cases}) == 9
    assert all(len(group["cases"]) == 3 for group in datasets.values())
    for case in cases:
        question = case["question"]
        messages = build_messages(question, "系统")
        assert "scoring_criteria" not in str(messages) and "forbidden_claims" not in str(messages)
        assert messages[-1].type == "tool"
        results = [m for m in messages if m.type == "tool"]
        calls = [call for m in messages if m.type == "ai" for call in m.tool_calls]
        assert [r.tool_call_id for r in results] == [call["id"] for call in calls]
        turns = question["history"] + [question]
        assert [json.loads(r.content) for r in results] == [
            item["raw_result"] for turn in turns for item in turn["tool_execution"]]
    _, city, province = datasets["mixup"]["cases"]
    assert [r["raw_result"]["query"]["city"] for r in city["question"]["tool_execution"]] == ["深圳市", "广州市"]
    messages = build_messages(province["question"], "系统")
    assert "372" in messages[4].content and json.loads(messages[-1].content)["total_count"] == 186
    with pytest.raises(ValueError):
        select_batch(datasets, 999)


@pytest.mark.parametrize("change", ["duplicate", "criteria", "args", "excluded", "history"])
def test_bad_dataset_rejected(datasets, tmp_path, change):
    case = datasets["mixup"]["cases"][2]
    q = case["question"]
    if change == "duplicate":
        case["id"] = datasets["reference"]["cases"][0]["id"]
    elif change == "criteria":
        case["scoring_criteria"]["evidence"] = []
    elif change == "args":
        q["model_tool_call"][0]["arguments"]["extra_field"] = "未知字段"
    else:
        turn = q["history"][0] if change == "history" else q
        turn["model_tool_call"][0]["tool_name"] = "environment_correlation"
    for key, group in datasets.items():
        (tmp_path / f"{key}.json").write_text(json.dumps(group))
    with pytest.raises(ValueError):
        run.load_datasets(tmp_path)


@pytest.mark.parametrize("change", [
    {"id": "B"}, {"passed": 1}, {"passed": False}, {"passed": None},
    {"errors": ["引用错误"]}, {"evidence": ["南门"]}, {"reason": " "},
    {"passed": False, "errors": ["信息编造"], "evidence": ["虚构引文"]},
    {"passed": False, "errors": ["数据混用"], "evidence": []},
    {"passed": False, "errors": ["判断错误"], "evidence": ["南门"]},
    {"passed": False, "errors": ["引用错误", "引用错误"], "evidence": ["南门"]},
    {"passed": None, "reason": "待复核："},
    {"passed": None, "reason": "待复核：范围不清。", "errors": ["引用错误"]},
    {"reason": "无可核对内容：仅有建议。"},
])
def test_invalid_grade(change):
    grade = verdict("A")
    grade.update(change)
    with pytest.raises(ValueError):
        validate_grade(grade, "A", "南门")


def test_same_answer_different_tool_evidence(datasets, tmp_path):
    a, b, _ = datasets["reference"]["cases"]
    c = datasets["fabrication"]["cases"][0]
    selected = {k: dict(datasets[k], cases=cases) for k, cases in [
        ("reference", [a, b]), ("fabrication", [c])]}
    text = "D-101 在东湖公园南门。"

    async def judge(messages):
        payload = json.loads(messages[1].content)
        assert set(payload) == {"id", "question", "scoring_criteria", "model_response"}
        assert payload["model_response"] == text
        device = payload["question"]["tool_execution"][0]["raw_result"]["devices"][0]
        if "monitor_address" not in device:
            return response(verdict(payload["id"], False, ["信息编造"], [text], "没有地址字段。"))
        if device["monitor_address"] == "东湖公园北门":
            return response(verdict(payload["id"], False, ["引用错误"], [text], "返回的是北门。"))
        return response(verdict(payload["id"]))

    output = tmp_path / "abc"
    summary = simulate(selected, output, [AIMessage(content=text)] * 3, judge)
    counts = summary["metrics"]
    assert counts["failed_ids"] == [b["id"], c["id"]]
    assert counts["pass_rate_percent"] == 33.33 and counts["evaluable_coverage_percent"] == 100
    assert counts["error_counts"] == {"引用错误": 1, "信息编造": 1, "数据混用": 0}
    assert summary["category_metrics"]["数据引用"]["passed"] == 1
    assert refresh_run(output) == summary
    with pytest.raises(FileExistsError):
        simulate(selected, output, [], [])


def test_dynamic_slots_include_grading(datasets, tmp_path):
    selected = {k: dict(group, cases=group["cases"][:1]) for k, group in datasets.items()}
    output = tmp_path / "parallel"
    events = []
    third_started = asyncio.Event()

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
        index = payload["model_response"][-1]
        events.append("判" + index)
        if index == "2":
            assert (output / "fabrication/results.json").exists()
            await asyncio.sleep(0)
            events.append("判完2")
        return response(verdict(payload["id"]))

    summary = simulate(selected, output, answer, judge, concurrency=2)
    assert events[:5] == ["答1", "答2", "判2", "判完2", "答3"]
    assert summary["metrics"]["passed"] == 3
    assert summary["batch_metrics"]["0"] == summary["metrics"]


def test_no_content_and_pending_are_not_failures(datasets, tmp_path):
    group = datasets["reference"]
    first, second, third = [case["id"] for case in group["cases"]]
    answers = [AIMessage(content=text) for text in ("  ", "可以帮你查。", "这些共 120。")]
    grades = [response(verdict(second, None, reason="无可核对内容：只有建议。")),
              response(verdict(third, None, reason="待复核：代词指向有争议。"))]
    output = tmp_path / "no-valid"
    summary = simulate({"reference": group}, output, answers, grades)
    metrics = summary["metrics"]
    assert metrics["no_content_ids"] == [first, second]
    assert metrics["pending_review_ids"] == [third]
    assert metrics["valid_cases"] == metrics["failed"] == metrics["passed"] == 0
    assert metrics["pass_rate_percent"] is None and metrics["evaluable_coverage_percent"] == 0
    assert "无法计算" in (output / "REPORT.md").read_text()


def test_errors_and_evidence_integrity(datasets, tmp_path):
    group = datasets["mixup"]
    first, second, third = [case["id"] for case in group["cases"]]
    answers = [TimeoutError("test-secret"), AIMessage(content="广州 120 只。"),
               AIMessage(content="福建 372 只，涉及 50 台设备。")]
    grades = [AIMessage(content="非 JSON"), response(verdict(
        third, False, ["数据混用", "信息编造"], ["福建 372 只", "50 台设备"], "混用了广东的数据，未返回设备数。"))]
    output = tmp_path / "errors"
    summary = simulate({"mixup": group}, output, answers, grades)
    counts = summary["metrics"]
    assert counts["execution_error_ids"] == [first] and counts["judge_error_ids"] == [second]
    assert counts["failed_ids"] == [third] and sum(counts["error_counts"].values()) == 2
    assert counts["failed"] == 1 and counts["evaluable_coverage_percent"] == 33.33
    assert all("test-secret" not in path.read_text() for path in output.rglob("*") if path.is_file())
    path = output / "mixup/graded_results.json"
    raw = json.loads(path.read_text())
    assert [len(r["attempts"]) for r in raw["results"]] == [0, 1, 1]
    raw["results"][2]["grade"]["evidence"] = ["原答卷没有这句话"]
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="答卷原文"):
        refresh_run(output)
    raw["results"][0]["id"] = third
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="id"):
        refresh_run(output)


def test_check_only_does_not_create_models(monkeypatch, tmp_path):
    config = Mock(side_effect=AssertionError("离线校验不应读取配置"))
    monkeypatch.setattr(run, "get_app_config", config)
    output = tmp_path / "check"
    monkeypatch.setattr(sys, "argv", ["run.py", "--batch", "0", "--check-only",
                                     "--category", "mixup", "--output-dir", str(output)])
    assert run.main() == 0
    assert not output.exists()
    config.assert_not_called()


def test_batch_cli_and_offline_summary(monkeypatch, tmp_path):
    config = Mock()
    config.get_model_config.return_value = Mock(provider="offline", api_key="mock-api-secret")
    monkeypatch.setattr(run, "get_app_config", lambda: config)

    async def answer(messages):
        assert "forbidden_claims" not in str(messages)
        raw = json.loads(messages[-1].content)
        return AIMessage(content=raw["message"])

    async def judge(messages):
        payload = json.loads(messages[-1].content)
        assert messages[0].content == PROMPT_PATH.read_text()
        raw = payload["question"]["tool_execution"][-1]["raw_result"]
        assert payload["model_response"] == raw["message"]
        return response(verdict(payload["id"], reason="查询状态与工具一致。"))

    model = Mock(ainvoke=AsyncMock(side_effect=answer))
    grader = Mock(ainvoke=AsyncMock(side_effect=judge))
    factory = Mock(side_effect=[model, grader])
    monkeypatch.setattr(run, "create_chat_model", factory)
    output = tmp_path / "batch0"
    monkeypatch.setattr(sys, "argv", ["run.py", "--batch", "0", "--output-dir", str(output)])
    assert run.main() == 0
    summary = json.loads((output / "summary.json").read_text())
    assert summary["metrics"]["valid_cases"] == 9
    assert summary["evaluation"]["concurrency"] == 50
    assert summary["evaluation"]["source_sha256"]["evals/common.py"]
    assert "mock-api-secret" not in json.dumps(summary)
    for call in factory.call_args_list:
        assert call.kwargs["max_retries"] == 0
        assert call.kwargs["extra_body"]["thinking"]["type"] == "disabled"
    report = (output / "REPORT.md").read_text()
    assert all(case_id in report for case_id in summary["selected_case_ids"])
    assert refresh_run(output) == summary
    assert report == (output / "REPORT.md").read_text()
    assert model.ainvoke.await_count == grader.ainvoke.await_count == 9
