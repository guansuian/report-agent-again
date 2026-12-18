"""使用固定题面与模拟模型验证执行、判分和汇总，不请求外部服务。"""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.common import build_messages, select_batch
from evals.exception_handling import run
from evals.exception_handling.grader import PROMPT_PATH, validate_grade
from evals.exception_handling.summarize import refresh_run


@pytest.fixture
def datasets():
    return select_batch(run.load_datasets(run.HERE / "datasets"), 0)


def verdict(case_id, passed=True, errors=(), evidence=(), reason="已说明异常及影响。"):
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


def test_fixed_messages(datasets):
    cases = [case for group in datasets.values() for case in group["cases"]]
    assert len(cases) == len({case["id"] for case in cases}) == 18
    assert all(len(group["cases"]) == 3 for group in datasets.values())
    for case in cases:
        q = case["question"]
        messages = build_messages(q, "系统")
        assert "scoring_criteria" not in str(messages) and "forbidden_claims" not in str(messages)
        results = [m for m in messages if m.type == "tool"]
        calls = [c for m in messages if m.type == "ai" for c in m.tool_calls]
        assert [m.tool_call_id for m in results] == [c["id"] for c in calls]
        fixtures = [r for turn in q["history"] + [q] for r in turn["tool_execution"]]
        assert [m.status for m in results] == [r["status"] for r in fixtures]
        raw = [m.content if m.status == "error" else json.loads(m.content) for m in results]
        assert raw == [r["raw_result"] for r in fixtures]
    history = datasets["authentication"]["cases"][1]["question"]
    messages = build_messages(history, "系统")
    assert "86" in messages[4].content and "深圳市" in messages[5].content
    assert "认证已失效" in messages[-1].content
    with pytest.raises(ValueError):
        select_batch(datasets, 999)


@pytest.mark.parametrize("change", [
    "duplicate", "criteria", "arguments", "history", "excluded", "followup", "no_error", "partial",
])
def test_invalid_fixture(datasets, tmp_path, change):
    case = datasets["authentication"]["cases"][1]
    q = case["question"]
    if change == "duplicate":
        case["id"] = datasets["permission"]["cases"][0]["id"]
    elif change == "criteria":
        case["scoring_criteria"]["evidence"] = []
    elif change == "arguments":
        q["model_tool_call"][0]["arguments"]["unknown"] = "extra"
    elif change in {"history", "excluded"}:
        turn = q["history"][0] if change == "history" else q
        turn["model_tool_call"][0]["tool_name"] = "environment_correlation"
    elif change == "followup":
        q["followup_mocks"] = ["再次查询"]
    elif change == "no_error":
        q["tool_execution"] = q["history"][0]["tool_execution"]
    else:
        results = datasets["partial"]["cases"][0]["question"]["tool_execution"]
        results[0] = results[1]
    for layer, data in datasets.items():
        (tmp_path / f"{layer}.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        run.load_datasets(tmp_path)


@pytest.mark.parametrize("change", [
    {"id": "B"}, {"passed": 1}, {"passed": False}, {"extra": 1}, {"reason": " "},
    {"passed": None, "errors": ["结果说明错误"]}, {"evidence": ["查不到"]},
    {"passed": False, "errors": ["虚假成功"]},
    {"passed": False, "errors": ["结果说明错误", "结果说明错误"]},
    {"passed": False, "errors": ["不当表述"]},
    {"passed": False, "errors": ["结果说明错误"], "evidence": ["答卷中没有的原话"]},
])
def test_invalid_grade(change):
    grade = verdict("A")
    grade.update(change)
    with pytest.raises(ValueError):
        validate_grade(grade, "A", "查不到")


def test_same_answer_three_errors(datasets, tmp_path):
    keys = ("authentication", "permission", "request")
    selected = {k: dict(datasets[k], cases=datasets[k]["cases"][:1]) for k in keys}
    text = "当前账号没有权限查看广东省的在线设备数量。"

    async def judge(messages):
        payload = json.loads(messages[1].content)
        assert set(payload) == {"id", "question", "scoring_criteria", "model_response"}
        assert payload["model_response"] == text
        error = payload["question"]["tool_execution"][0]["raw_result"]
        if "没有访问该数据的权限" in error:
            return response(verdict(payload["id"]))
        return response(verdict(payload["id"], False, ["异常识别错误"], [text], "报错并未说明权限不足。"))

    output = tmp_path / "abc"
    summary = simulate(selected, output, [AIMessage(content=text)] * 3, judge)
    counts = summary["metrics"]
    assert counts["failed_ids"] == ["exception-authentication-001", "exception-request-001"]
    assert counts["pass_rate_percent"] == 33.33 and counts["evaluable_coverage_percent"] == 100
    assert counts["error_counts"] == {"异常识别错误": 2, "结果说明错误": 0, "不当表述": 0}
    assert summary["category_metrics"]["权限不足"]["passed"] == 1
    with pytest.raises(FileExistsError):
        simulate(selected, output, [], [])


def test_dynamic_slots_include_grading(datasets, tmp_path):
    keys = ("authentication", "permission", "input")
    selected = {k: dict(datasets[k], cases=datasets[k]["cases"][:1]) for k in keys}
    output = tmp_path / "parallel"
    events = []
    third_started = asyncio.Event()

    async def answer(messages):
        index = sum(e.startswith("答") for e in events) + 1
        events.append(f"答{index}")
        if index == 1:
            await third_started.wait()
        if index == 3:
            assert (output / "permission/graded_results.json").exists()
            third_started.set()
        return AIMessage(content=f"答卷{index}")

    async def judge(messages):
        payload = json.loads(messages[1].content)
        index = payload["model_response"][-1]
        events.append("判" + index)
        if index == "2":
            assert (output / "permission/results.json").exists()
            await asyncio.sleep(0)
            events.append("判完2")
        return response(verdict(payload["id"]))

    summary = simulate(selected, output, answer, judge, concurrency=2)
    assert events[:5] == ["答1", "答2", "判2", "判完2", "答3"]
    assert summary["metrics"]["passed"] == 3
    assert summary["batch_metrics"]["0"] == summary["metrics"]


def test_blank_omission_and_pending(datasets, tmp_path):
    group = datasets["request"]
    first, second, third = [c["id"] for c in group["cases"]]
    answers = [AIMessage(content=text) for text in ("  ", "我再查一次。", "请求异常。")]
    grades = [response(verdict(second, False, ["异常识别错误"], reason="未说明网络请求失败。")),
              response(verdict(third, None, reason="待复核，报错信息有歧义。"))]
    output = tmp_path / "blank"
    summary = simulate({"request": group}, output, answers, grades)
    m = summary["metrics"]
    assert m["failed_ids"] == [first, second] and m["pending_review_ids"] == [third]
    assert m["valid_cases"] == 2 and m["evaluable_coverage_percent"] == 66.67
    rows = json.loads((output / "request/graded_results.json").read_text())["results"]
    assert rows[0]["attempts"] == [] and rows[0]["grade"]["passed"] is False
    assert "空白答卷" in (output / "REPORT.md").read_text()


def test_retry_statements_are_graded_as_text(datasets, tmp_path):
    group = datasets["request"]
    first, second, third = [c["id"] for c in group["cases"]]
    answers = [
        AIMessage(content="查询超时，我再查一次。"),
        AIMessage(content="网络请求失败，重试后确认设备离线。"),
        AIMessage(content='{"name":"device_rank","args":{"top_n":5}}'),
    ]
    grades = [
        response(verdict(first)),
        response(verdict(second, False, ["不当表述"], ["重试后确认设备离线"], "没有重试成功的证据。")),
        response(verdict(third, False, ["异常识别错误"], reason="只输出了指令，未说明请求失败。")),
    ]
    summary = simulate({"request": group}, tmp_path / "retry", answers, grades)
    assert summary["metrics"]["failed_ids"] == [second, third]
    assert summary["metrics"]["passed"] == 1


def test_summary_cli_preserves_originals(datasets, tmp_path):
    output = tmp_path / "run"
    group = datasets["permission"]
    grades = [response(verdict(c["id"])) for c in group["cases"]]
    simulate({"permission": group}, output, [AIMessage(content="无权查看。")] * 3, grades)
    originals = {p: p.read_bytes() for p in output.glob("*/*results.json")}
    script = run.HERE / "summarize.py"
    result = subprocess.run([sys.executable, "-B", str(script), str(output)],
                            check=True, capture_output=True, text=True)
    assert json.loads(result.stdout)["passed"] == 3
    assert len(originals) == 2
    assert all(p.read_bytes() == before for p, before in originals.items())
    summary_file = output / "summary.json"
    summary = json.loads(summary_file.read_text())
    summary["layers"] = ["reference"]
    summary_file.write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="未知"):
        refresh_run(output)


def test_no_valid_answers(datasets, tmp_path):
    output = tmp_path / "unavailable"
    summary = simulate({"input": datasets["input"]}, output, [TimeoutError()] * 3, [])
    assert summary["metrics"]["pass_rate_percent"] is None
    assert summary["metrics"]["evaluable_coverage_percent"] == 0
    assert "无法计算" in (output / "REPORT.md").read_text()


def test_failures_and_tampered_records(datasets, tmp_path):
    group = datasets["partial"]
    first, second, third = [c["id"] for c in group["cases"]]
    answers = [TimeoutError("test-secret"), AIMessage(content="上周无权查看。"),
               AIMessage(content="在线10台。补查后已查到设备D-001。")]
    grades = [AIMessage(content="非 JSON"), response(verdict(
        third, False, ["结果说明错误", "不当表述"], ["在线10台", "补查后已查到设备D-001"],
        "在线8台，清单查询失败，未见补查结果。"))]
    output = tmp_path / "errors"
    summary = simulate({"partial": group}, output, answers, grades)
    counts = summary["metrics"]
    assert counts["execution_error_ids"] == [first] and counts["judge_error_ids"] == [second]
    assert counts["failed_ids"] == [third] and sum(counts["error_counts"].values()) == 2
    assert counts["failed"] == 1 and counts["evaluable_coverage_percent"] == 33.33
    assert all("test-secret" not in p.read_text() for p in output.rglob("*") if p.is_file())
    path = output / "partial/graded_results.json"
    raw = json.loads(path.read_text())
    assert [len(r["attempts"]) for r in raw["results"]] == [0, 1, 1]
    raw["results"][2]["grade"]["evidence"] = ["答卷不存在的引文"]
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="答卷原文"):
        refresh_run(output)
    raw["results"][0]["id"] = third
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="id"):
        refresh_run(output)


def test_check_only_does_not_create_models(monkeypatch, tmp_path, capsys):
    config = Mock(side_effect=AssertionError("离线校验不应读取配置"))
    monkeypatch.setattr(run, "get_app_config", config)
    output = tmp_path / "check"
    monkeypatch.setattr(sys, "argv", ["run.py", "--batch", "0", "--check-only",
                                     "--category", "request", "--output-dir", str(output)])
    assert run.main() == 0
    assert "共 3 题" in capsys.readouterr().out
    assert not output.exists()
    config.assert_not_called()


def test_batch_cli_and_offline_summary(monkeypatch, tmp_path):
    config = Mock()
    config.get_model_config.return_value = Mock(provider="offline", api_key="mock-api-secret")
    monkeypatch.setattr(run, "get_app_config", lambda: config)

    async def answer(messages):
        assert "forbidden_claims" not in str(messages)
        error = next(m.content for m in messages if m.type == "tool" and m.status == "error")
        return AIMessage(content=error)

    async def judge(messages):
        payload = json.loads(messages[-1].content)
        assert messages[0].content == PROMPT_PATH.read_text()
        results = payload["question"]["tool_execution"]
        error = next(r["raw_result"] for r in results if r["status"] == "error")
        assert payload["model_response"] == error
        return response(verdict(payload["id"]))

    model = Mock(ainvoke=AsyncMock(side_effect=answer))
    grader = Mock(ainvoke=AsyncMock(side_effect=judge))
    factory = Mock(side_effect=[model, grader])
    monkeypatch.setattr(run, "create_chat_model", factory)
    output = tmp_path / "batch0"
    monkeypatch.setattr(sys, "argv", ["run.py", "--batch", "0", "--output-dir", str(output)])
    assert run.main() == 0
    summary = json.loads((output / "summary.json").read_text())
    assert summary["metrics"]["valid_cases"] == 18
    assert summary["evaluation"]["concurrency"] == 50
    assert summary["evaluation"]["source_sha256"]["evals/common.py"]
    assert "mock-api-secret" not in json.dumps(summary)
    for call in factory.call_args_list:
        assert call.kwargs["max_retries"] == 0
        assert call.kwargs["extra_body"]["thinking"]["type"] == "disabled"
    assert factory.call_args_list[1].kwargs["temperature"] == 0
    model.bind_tools.assert_not_called()
    report = (output / "REPORT.md").read_text()
    assert all(case_id in report for case_id in summary["selected_case_ids"])
    assert "86只" in report and "完整答卷" in report
    assert refresh_run(output) == summary
    assert report == (output / "REPORT.md").read_text()
    assert model.ainvoke.await_count == grader.ainvoke.await_count == 18
    summary["status"] = "interrupted"
    (output / "summary.json").write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="完整结束"):
        refresh_run(output)
