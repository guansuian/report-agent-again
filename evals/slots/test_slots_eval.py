"""离线检查真实 Agent 图的多轮流程；不连接模型、公司接口或数据库。"""

import asyncio
import copy
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.slots.grader import ClarificationJudge, create_judge, get_tool_schemas, grade_report, grade_step
from evals.slots.run import empty_case, load_dataset, run_dataset
from evals.slots.summarize import summarize_grades
from core.config.app_config import AppConfig
from core.tools.builtins.clarification_tool import ask_clarification_tool


class ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.fixture(scope="module")
def schemas():
    return get_tool_schemas()


@pytest.fixture
def config():
    config = AppConfig()
    config.memory.enabled = True
    config.summarization.enabled = False
    config.token_usage_enabled = False
    return config



def make_judge(verdict="pass", reasons=None):
    model = Mock()
    response = {"verdict": verdict, "reasons": reasons or ["已问全日期，没有重复问省份。"]}
    model.ainvoke = AsyncMock(return_value=AIMessage(content=json.dumps(response, ensure_ascii=False)))
    return ClarificationJudge(model, "fake-judge")


def check_step(expected, record, schemas, *, judge=None):
    judge = judge if judge is not None else make_judge()
    context = {"current_input": "查询广东省的监测总量。", "model_requests": []}
    return asyncio.run(grade_step(expected, record, schemas, judge=judge, context=context))


def check_report(report, schemas):
    return asyncio.run(grade_report(report, schemas, judge=make_judge()))


def call(name, args, call_id="call-1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def compose_args(province="广东省"):
    return {"start_time": "2026-11-01", "end_time": "2026-11-07", "province": province}


def compose_expected(province="广东省"):
    return {"action": "tool", "tool": "species_compose", "call_count": 1,
            "args": compose_args(province), "unset_slots": ["city", "species", "sex", "dev_ids"]}


def clarify_expected():
    return {"action": "clarification", "tool": "ask_clarification",
            "required_slots": ["start_time", "end_time"], "forbidden_slots": ["province", "sex"]}


def clarify_args(question="请提供查询的开始日期和结束日期。"):
    return {"question": question, "clarification_type": "missing_info",
            "fields": [{"name": "start_date", "label": "开始日期", "type": "date"},
                       {"name": "end_date", "label": "结束日期", "type": "date"}]}


def two_step_case():
    return {"id": "complete", "batch": 0, "category": "追问后的参数补充", "steps": [
        {"input": "查询广东省全部设备、全部蚊种、全部性别的监测总量。", "expected": clarify_expected()},
        {"input": "2026年11月1日至7日。", "expected": compose_expected()},
    ]}


def raw_step(message, index=1):
    return {"step": index, "status": "completed", "error": None, "model_requests": [],
            "actual": {"action": "clarification" if message.tool_calls and message.tool_calls[0]["name"] == "ask_clarification" else "tool",
                       "content": message.content, "tool_calls": message.tool_calls,
                       "invalid_tool_calls": message.invalid_tool_calls}}


def run(tmp_path, case, responses, config, schemas):
    executed = []

    def forbidden_business(**kwargs):
        executed.append(kwargs)
        raise AssertionError("实际业务函数不应该执行")

    business = StructuredTool.from_function(
        func=forbidden_business, name="species_compose", description="测试业务工具",
        args_schema=schemas["species_compose"],
    )
    model = ScriptedModel(responses=responses)
    dataset = {"version": 1, "name": "offline", "cases": [case]}
    output = tmp_path / "run"
    report = asyncio.run(run_dataset(
        dataset, model=model, model_name="fake", version="test", app_config=config,
        output_dir=output, evaluation={}, judge=make_judge(), schemas=schemas, tools=[business, ask_clarification_tool],
    ))
    assert executed == []
    raw = json.loads((output / "results.json").read_text())
    graded = json.loads((output / "graded_results.json").read_text())
    assert raw == report
    assert graded == check_report(raw, schemas)
    for record in raw["results"]:
        assert "score" not in record and "verdict" not in record
        for step in record["steps"]:
            assert "score" not in step and "verdict" not in step
    return raw["results"][0], graded["results"][0]


def test_real_clarification_then_user_answer(tmp_path, config, schemas):
    raw, grade = run(tmp_path, two_step_case(), [
        call("ask_clarification", clarify_args()),
        call("species_compose", compose_args(), "call-2"),
    ], config, schemas)
    assert grade["score"] == grade["max_score"] == 2
    messages = raw["steps"][1]["model_requests"][0]["messages"][0]
    assert any(message["type"] == "tool" and message["tool_call_id"] == "call-1" for message in messages)
    assert any(message["type"] == "tool" and message.get("artifact", {}).get("human_input") for message in messages)
    assert any(message["type"] == "human" and "广东省" in message["content"] for message in messages)
    assert any(message["type"] == "human" and message["content"] == "2026年11月1日至7日。" for message in messages)
    # 不是预先编写的历史，而是模型在第一步真实返回的工具调用。
    assert raw["steps"][0]["model_responses"][0]["messages"][0]["tool_calls"][0]["name"] == "ask_clarification"


def test_fail_first_stops_without_second_model_call(tmp_path, config, schemas):
    raw, grade = run(tmp_path, two_step_case(), [
        call("species_compose", compose_args()),
    ], config, schemas)
    assert grade["verdict"] == "fail" and grade["score"] == 0 and grade["max_score"] == 2
    assert raw["steps"][1]["status"] == "not_run"
    assert raw["steps"][1]["model_requests"] == []
    assert grade["steps"][1]["verdict"] == "not_run"


def test_second_step_wrong_preserves_one_point(tmp_path, config, schemas):
    _, grade = run(tmp_path, two_step_case(), [
        call("ask_clarification", clarify_args()),
        call("species_compose", compose_args("福建省"), "call-2"),
    ], config, schemas)
    assert grade["verdict"] == "fail" and grade["score"] == 1
    assert any("province" in reason for reason in grade["steps"][1]["reasons"])


def test_business_fixture_and_actual_continuation(tmp_path, config, schemas):
    case = {"id": "inherit", "batch": 0, "category": "多轮条件更新", "steps": [
        {"input": "查询广东省2026年11月1日至7日的总量。", "expected": compose_expected(), "tool_result": "固定测试结果：总量为100只。"},
        {"input": "换成福建省，其他条件不变。", "expected": compose_expected("福建省")},
    ]}
    raw, grade = run(tmp_path, case, [
        call("species_compose", compose_args()),
        AIMessage(content="广东省总量为100只。"),
        call("species_compose", compose_args("福建省"), "call-2"),
    ], config, schemas)
    assert grade["score"] == 2
    messages = raw["steps"][1]["model_requests"][0]["messages"][0]
    assert any(message["type"] == "tool" and message["content"] == "固定测试结果：总量为100只。" for message in messages)
    assert any(message["type"] == "ai" and message["content"] == "广东省总量为100只。" for message in messages)


def test_additional_query_in_continuation_is_not_hidden(tmp_path, config, schemas):
    case = two_step_case()
    case["steps"][0] = {"input": "查广东省总量。", "expected": compose_expected(), "tool_result": "测试结果"}
    raw, grade = run(tmp_path, case, [
        call("species_compose", compose_args()),
        call("species_compose", compose_args("福建省"), "extra"),
    ], config, schemas)
    assert grade["score"] == 0
    assert len(raw["steps"][0]["actual"]["tool_calls"]) == 2
    assert raw["steps"][1]["status"] == "not_run"


def test_timeout_has_no_final_score_and_keeps_evidence(tmp_path, config, schemas):
    class SlowModel(ScriptedModel):
        async def _agenerate(self, *args, **kwargs):
            await asyncio.sleep(1)
            return await super()._agenerate(*args, **kwargs)

    dataset = {"version": 1, "name": "timeout", "cases": [two_step_case()]}
    output = tmp_path / "timeout"
    asyncio.run(run_dataset(
        dataset, model=SlowModel(responses=[AIMessage(content="unused")]), model_name="fake",
        version="test", app_config=config, output_dir=output, evaluation={}, timeout=0.02, judge=make_judge(), schemas=schemas,
        tools=[ask_clarification_tool],
    ))
    raw = json.loads((output / "results.json").read_text())["results"][0]
    grade = json.loads((output / "graded_results.json").read_text())["results"][0]
    assert raw["steps"][0]["error"]["type"] == "TimeoutError"
    assert raw["steps"][0]["model_requests"]
    assert raw["steps"][1]["status"] == "not_run"
    assert grade["score"] is None and grade["verdict"] == "not_evaluable"


def test_fixed_reference_time_replaces_today(tmp_path, config, schemas):
    case = two_step_case()
    case["reference_time"] = "2020-01-02T10:00:00+08:00"
    case["steps"] = case["steps"][:1]
    raw, _ = run(tmp_path, case, [call("ask_clarification", clarify_args())], config, schemas)
    messages = raw["steps"][0]["model_requests"][0]["messages"][0]
    assert any("2020-01-02T10:00:00+08:00" in message["content"] for message in messages)
    assert not any(message.get("additional_kwargs", {}).get("reminder_date") for message in messages)


def test_nested_intervals_validate_generated_ids_and_defaults(schemas):
    expected = {"action": "tool", "tool": "environment_distribution", "call_count": 1, "args": {
        **compose_args(), "axes": [{"sensor_type": "temp", "intervals": [
            {"lower": 15, "upper": 25, "lower_inclusive": True, "upper_inclusive": False}]}]},
        "unset_slots": ["sexes"]}
    args = {**compose_args(), "axes": [{"sensor_type": "temp", "intervals": [{"id": "any-name", "lower": 15, "upper": 25}]}]}
    assert check_step(expected, raw_step(call("environment_distribution", args)), schemas)["score"] == 1
    args["axes"][0]["intervals"][0]["upper_inclusive"] = True
    assert check_step(expected, raw_step(call("environment_distribution", args)), schemas)["score"] == 0
    del args["axes"][0]["intervals"][0]["id"]
    assert check_step(expected, raw_step(call("environment_distribution", args)), schemas)["score"] == 0


def test_clear_filter_is_not_unknown_or_empty(schemas):
    expected = compose_expected()
    for value in ["unknown", ""]:
        raw = raw_step(call("species_compose", {**compose_args(), "sex": value}))
        assert check_step(expected, raw, schemas)["score"] == 0
    for args in [compose_args(), {**compose_args(), "sex": None}]:
        assert check_step(expected, raw_step(call("species_compose", args)), schemas)["score"] == 1


def test_judge_can_request_review(schemas):
    args = clarify_args("请按你们内部方便的方式把需要的东西发过来。")
    judge = make_judge("not_evaluable", ["文字要求不清楚，需要人工确认。"])
    grade = check_step(clarify_expected(), raw_step(call("ask_clarification", args)), schemas, judge=judge)
    assert grade["verdict"] == "not_evaluable" and grade["score"] is None


def test_extra_question_uses_model_verdict(schemas):
    args = clarify_args()
    args["fields"].append({"name": "province", "label": "省份", "type": "text", "required": True})
    judge = make_judge("fail", ["已经明确广东省，却要求重新填写省份。"])
    grade = check_step(clarify_expected(), raw_step(call("ask_clarification", args)), schemas, judge=judge)
    assert grade["verdict"] == "fail" and grade["score"] == 0
    assert grade["reasons"] == ["已经明确广东省，却要求重新填写省份。"]


def test_regrade_cannot_invent_unexecuted_second_step(schemas):
    case = two_step_case()
    record = empty_case(case)
    record["steps"][0] = raw_step(call("ask_clarification", clarify_args()))
    report = {"version": "test", "model": "fake", "dataset": {"cases": [case]}, "results": [record]}
    record["steps"][0]["input"] = case["steps"][0]["input"]
    before = copy.deepcopy(report)
    grade = check_report(report, schemas)["results"][0]
    assert grade["verdict"] == "not_evaluable" and grade["score"] is None
    assert grade["steps"][0]["score"] == 1
    assert report == before


def test_dataset_rejects_missing_fixture_before_model_call(tmp_path, schemas):
    case = two_step_case()
    case["steps"][0] = {"input": "查广东。", "expected": compose_expected()}
    p = tmp_path / "invalid.json"
    p.write_text(json.dumps({"version": 1, "name": "bad", "cases": [case]}))
    with pytest.raises(ValueError, match="tool_result"):
        load_dataset(p, schemas)


def test_independent_cases_do_not_share_history(tmp_path, config, schemas):
    first = {"id": "first", "batch": 0, "category": "基础参数提取", "steps": [
        {"input": "ONLY_FIRST_CASE：广东省查询。", "expected": compose_expected()}]}
    second = {"id": "second", "batch": 0, "category": "基础参数提取", "steps": [
        {"input": "福建省查询。", "expected": compose_expected("福建省")}]}
    output = tmp_path / "isolated"
    report = asyncio.run(run_dataset(
        {"version": 1, "name": "isolated", "cases": [first, second]},
        model=ScriptedModel(responses=[call("species_compose", compose_args()),
                                      call("species_compose", compose_args("福建省"), "call-2")]),
        model_name="fake", version="test", app_config=config, output_dir=output, evaluation={}, judge=make_judge(), schemas=schemas,
    ))
    requests = report["results"][1]["steps"][0]["model_requests"]
    assert "ONLY_FIRST_CASE" not in json.dumps(requests, ensure_ascii=False)
    assert all(grade["score"] == 1 for grade in check_report(report, schemas)["results"])


def test_second_step_connection_error_retains_first_point(tmp_path, config, schemas):
    class BrokenSecondModel(ScriptedModel):
        async def _agenerate(self, *args, **kwargs):
            if self.i == 1:
                raise ConnectionError("offline connection error")
            return await super()._agenerate(*args, **kwargs)

    output = tmp_path / "second-error"
    report = asyncio.run(run_dataset(
        {"version": 1, "name": "broken", "cases": [two_step_case()]},
        model=BrokenSecondModel(responses=[call("ask_clarification", clarify_args()), AIMessage(content="unused")]),
        model_name="fake", version="test", app_config=config, output_dir=output, evaluation={}, judge=make_judge(), schemas=schemas,
    ))
    grade = check_report(report, schemas)["results"][0]
    assert grade["score"] is None and grade["verdict"] == "not_evaluable"
    assert grade["steps"][0]["score"] == 1
    assert report["results"][0]["steps"][1]["error"]["type"] == "ConnectionError"


def test_cancelled_run_persists_partial_records(tmp_path, config, schemas):
    entered = asyncio.Event()

    class CancelModel(ScriptedModel):
        async def _agenerate(self, *args, **kwargs):
            entered.set()
            await asyncio.sleep(10)
            return await super()._agenerate(*args, **kwargs)

    output = tmp_path / "cancelled"

    async def cancel_running_job():
        task = asyncio.create_task(run_dataset(
            {"version": 1, "name": "cancelled", "cases": [two_step_case()]},
            model=CancelModel(responses=[AIMessage(content="unused")]), model_name="fake",
            version="test", app_config=config, output_dir=output, evaluation={}, judge=make_judge(), schemas=schemas,
        ))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_running_job())
    raw = json.loads((output / "results.json").read_text())["results"][0]
    grade = json.loads((output / "graded_results.json").read_text())["results"][0]
    assert raw["steps"][0]["error"]["type"] == "CancelledError"
    assert raw["steps"][1]["status"] == "not_run"
    assert grade["score"] is None


def test_filter_list_order_does_not_change_query(schemas):
    expected = compose_expected()
    expected["args"]["dev_ids"] = [1, 2]
    expected["unset_slots"].remove("dev_ids")
    raw = raw_step(call("species_compose", {**compose_args(), "dev_ids": [2, 1]}))
    assert check_step(expected, raw, schemas)["score"] == 1


def test_wrong_axes_container_is_model_error(schemas):
    expected = {"action": "tool", "tool": "environment_distribution", "args": compose_args()}
    raw = raw_step(call("environment_distribution", {**compose_args(), "axes": {"axes": []}}))
    grade = check_step(expected, raw, schemas)
    assert grade["verdict"] == "fail" and grade["score"] == 0


def test_grader_rejects_mismatched_step_identity(schemas):
    case = two_step_case()
    raw = empty_case(case)
    raw["steps"][0]["input"] = "其他题的输入"
    report = {"version": "test", "model": "fake", "dataset": {"cases": [case]}, "results": [raw]}
    with pytest.raises(ValueError, match="用户输入"):
        check_report(report, schemas)


def test_runtime_saves_cached_grades_without_regrading(tmp_path, config, schemas, monkeypatch):
    from evals.slots import grader as grading
    from evals.slots import run as runner

    live_check = AsyncMock(wraps=runner.grade_step)
    offline_check = AsyncMock(wraps=grading.grade_step)
    monkeypatch.setattr(runner, "grade_step", live_check)
    monkeypatch.setattr(grading, "grade_step", offline_check)
    other = {"id": "other", "batch": 0, "category": "基础参数提取", "steps": [
        {"input": "广东省2026年11月1日至7日的总量。", "expected": compose_expected()}]}
    output = tmp_path / "cached"
    asyncio.run(runner.run_dataset(
        {"version": 1, "name": "cached", "cases": [two_step_case(), other]},
        model=ScriptedModel(responses=[call("ask_clarification", clarify_args()),
                                      call("species_compose", compose_args(), "call-2"),
                                      call("species_compose", compose_args(), "call-3")]),
        model_name="fake", version="test", app_config=config, output_dir=output, evaluation={}, judge=make_judge(), schemas=schemas,
    ))
    assert live_check.call_count == 3  # 共三步，各判一次。
    assert offline_check.call_count == 0  # 初始化、保存和打印成绩均不重判。
    graded = json.loads((output / "graded_results.json").read_text())
    assert [case["score"] for case in graded["results"]] == [2, 1]


def test_paraphrased_question_uses_judge_and_keeps_full_payload(schemas):
    args = clarify_args("您想查询哪段时间？")
    args["context"] = "广东省已明确，不需要再选地区。"
    args["fields"].append({"name": "device", "label": "设备（可选，不填则查询全部）",
                           "type": "text", "required": False})
    judge = make_judge()
    grade = check_step(clarify_expected(), raw_step(call("ask_clarification", args)), schemas, judge=judge)
    assert grade["verdict"] == "pass" and grade["score"] == 1
    messages = judge.model.ainvoke.call_args.args[0]
    assert messages[0].content == judge.prompt
    payload = json.loads(messages[1].content)
    assert payload["actual"]["tool_calls"][0]["args"] == args
    assert payload["expected"] == clarify_expected()


def test_model_can_fail_even_when_fields_match(schemas):
    judge = make_judge("fail", ["表单问全日期，但正文又要求必须提供设备ID。"])
    args = clarify_args("请提供日期，还必须提供设备ID。")
    grade = check_step(clarify_expected(), raw_step(call("ask_clarification", args)), schemas, judge=judge)
    assert grade["verdict"] == "fail" and grade["score"] == 0
    assert json.loads(grade["judge_response"])["verdict"] == "fail"


def test_code_checks_do_not_call_judge(schemas):
    judge = make_judge()
    valid = check_step(compose_expected(), raw_step(call("species_compose", compose_args())), schemas, judge=judge)
    assert valid["verdict"] == "pass"
    wrong_tool = check_step(clarify_expected(), raw_step(call("species_compose", compose_args())), schemas, judge=judge)
    assert wrong_tool["verdict"] == "fail"
    bad_args = clarify_args()
    bad_args["clarification_type"] = "not-a-valid-type"
    invalid = check_step(clarify_expected(), raw_step(call("ask_clarification", bad_args)), schemas, judge=judge)
    assert invalid["verdict"] == "fail"
    expected = {**clarify_expected(), "call_count": 1}
    duplicate = raw_step(call("ask_clarification", clarify_args()))
    duplicate["actual"]["tool_calls"].append(call("ask_clarification", clarify_args(), "second").tool_calls[0])
    assert check_step(expected, duplicate, schemas, judge=judge)["verdict"] == "fail"
    judge.model.ainvoke.assert_not_called()


@pytest.mark.parametrize("reply", [
    "", "not json", "[]", '{"verdict":"pass"}',
    '{"verdict":"maybe","reasons":["不确定"]}',
    '{"verdict":"pass","reasons":[]}',
    '{"verdict":"pass","reasons":"正确"}',
    '{"verdict":"pass","reasons":[""]}',
    '{"verdict":"pass","reasons":[1]}',
    '{"verdict":"pass","reasons":["正确"],"score":1}',
])
def test_bad_judge_response_is_not_model_failure(schemas, reply):
    judge = make_judge()
    judge.model.ainvoke.return_value = AIMessage(content=reply)
    grade = check_step(clarify_expected(), raw_step(call("ask_clarification", clarify_args())), schemas, judge=judge)
    assert grade["verdict"] == "not_evaluable" and grade["score"] is None
    assert grade["judge_response"] == reply
    judge.model.ainvoke.assert_awaited_once()


@pytest.mark.parametrize("error", [TimeoutError("judge timeout"), ConnectionError("judge offline")])
def test_judge_request_error_is_not_evaluable(schemas, error):
    judge = make_judge()
    judge.model.ainvoke.side_effect = error
    grade = check_step(clarify_expected(), raw_step(call("ask_clarification", clarify_args())), schemas, judge=judge)
    assert grade["verdict"] == "not_evaluable" and grade["score"] is None
    assert grade["judge_response"] is None
    assert type(error).__name__ in grade["reasons"][0]
    judge.model.ainvoke.assert_awaited_once()


def test_judge_wait_respects_remaining_step_timeout(schemas):
    judge = make_judge()

    async def slow_reply(messages):
        await asyncio.sleep(1)
        return AIMessage(content='{"verdict":"pass","reasons":["正确"]}')

    judge.model.ainvoke.side_effect = slow_reply
    raw = raw_step(call("ask_clarification", clarify_args()))
    grade = asyncio.run(grade_step(clarify_expected(), raw, schemas, judge=judge,
                                   context={"current_input": "查广东省总量。"}, timeout=0.01))
    assert grade["verdict"] == "not_evaluable" and grade["score"] is None
    assert "TimeoutError" in grade["reasons"][0]


def test_prompt_snapshot_does_not_change_when_file_is_edited(tmp_path, monkeypatch):
    from evals.slots import grader

    prompt_path = tmp_path / "prompt.md"
    prompt_path.write_text("最初的判分要求")
    monkeypatch.setattr(grader, "PROMPT_PATH", prompt_path)
    judge = make_judge()
    prompt_path.write_text("后来修改的判分要求")
    assert judge.metadata()["judge_prompt"]["content"] == "最初的判分要求"


@pytest.mark.parametrize("verdict, score", [("fail", 0), ("not_evaluable", None)])
def test_judge_nonpass_stops_real_multistep_run(tmp_path, config, schemas, verdict, score):
    judge = make_judge(verdict, ["本步追问未满足要求或需要复核。"])
    output = tmp_path / "judge-stop"
    model = ScriptedModel(responses=[call("ask_clarification", clarify_args())])
    report = asyncio.run(run_dataset(
        {"version": 1, "name": "judge-stop", "cases": [two_step_case()]},
        model=model, model_name="fake", version="test", app_config=config,
        output_dir=output, evaluation={}, judge=judge, schemas=schemas,
    ))
    raw = report["results"][0]
    assert raw["steps"][0]["status"] == "completed" and raw["steps"][0]["error"] is None
    assert raw["steps"][1]["status"] == "not_run"
    grades = json.loads((output / "graded_results.json").read_text())
    assert grades["results"][0]["verdict"] == verdict
    assert grades["results"][0]["score"] == score
    judge.model.ainvoke.assert_awaited_once()


def test_judge_sees_real_history_but_not_future_answers(tmp_path, config, schemas):
    case = two_step_case()
    case["reference_time"] = "2026-11-30T10:00:00+08:00"
    case["steps"][0]["tool_result"] = "FUTURE_FIXTURE_MUST_NOT_LEAK"
    case["steps"][1]["input"] = "FUTURE_ANSWER_MUST_NOT_LEAK"
    judge = make_judge("not_evaluable", ["测试在第一步停止。"])
    output = tmp_path / "context"
    asyncio.run(run_dataset(
        {"version": 1, "name": "context", "cases": [case]},
        model=ScriptedModel(responses=[call("ask_clarification", clarify_args())]),
        model_name="tested-model", version="test", app_config=config,
        output_dir=output, evaluation={}, judge=judge, schemas=schemas,
    ))
    payload_text = judge.model.ainvoke.call_args.args[0][1].content
    payload = json.loads(payload_text)
    assert payload["context"]["current_input"] == case["steps"][0]["input"]
    assert case["reference_time"] in payload_text
    assert "FUTURE_ANSWER_MUST_NOT_LEAK" not in payload_text
    assert "FUTURE_FIXTURE_MUST_NOT_LEAK" not in payload_text
    grades = json.loads((output / "graded_results.json").read_text())
    assert grades["model"] == "tested-model" and grades["judge_model"] == "fake-judge"
    assert grades["judge_prompt"]["content"] == judge.prompt
    metrics = summarize_grades(grades)
    assert metrics["model"] == "tested-model" and metrics["judge_model"] == "fake-judge"


def test_judge_configuration_is_explicit_and_uses_existing_factory(config, monkeypatch):
    from evals.slots import grader

    dataset = {"cases": [two_step_case()]}
    factory = Mock(return_value=Mock())
    monkeypatch.setattr(grader, "create_chat_model", factory)
    with pytest.raises(ValueError, match="--judge-model"):
        create_judge(None, dataset, app_config=config)
    factory.assert_not_called()
    judge = create_judge("chosen-judge", dataset, app_config=config)
    assert judge.model_name == "chosen-judge"
    factory.assert_called_once_with("chosen-judge", app_config=config, attach_tracing=False,
                                    temperature=0, max_retries=0)
    assert create_judge(None, {"cases": []}, app_config=config) is None


def test_missing_judge_rejected_before_run(tmp_path, config, schemas):
    output = tmp_path / "no-judge"
    with pytest.raises(ValueError, match="判分模型"):
        asyncio.run(run_dataset(
            {"version": 1, "name": "no-judge", "cases": [two_step_case()]},
            model=ScriptedModel(responses=[AIMessage(content="unused")]), model_name="fake",
            version="test", app_config=config, output_dir=output, evaluation={}, schemas=schemas,
        ))
    assert not output.exists()


def test_business_only_run_needs_no_judge(tmp_path, config, schemas):
    case = {"id": "business-only", "batch": 0, "category": "基础参数提取", "steps": [
        {"input": "查广东省2026年11月1日至7日总量。", "expected": compose_expected()}]}
    output = tmp_path / "business-only"
    asyncio.run(run_dataset(
        {"version": 1, "name": "business-only", "cases": [case]},
        model=ScriptedModel(responses=[call("species_compose", compose_args())]),
        model_name="tested-model", version="test", app_config=config,
        output_dir=output, evaluation={}, schemas=schemas,
    ))
    grades = json.loads((output / "graded_results.json").read_text())
    assert grades["judge_model"] is None and grades["judge_prompt"] is None
    assert grades["results"][0]["score"] == 1
    assert summarize_grades(grades)["judge_model"] is None


def test_second_clarification_judge_receives_actual_prior_dialogue(tmp_path, config, schemas):
    case = two_step_case()
    case["steps"].insert(1, {
        "input": "开始日期是2026年11月1日。",
        "expected": {"action": "clarification", "tool": "ask_clarification",
                     "required_slots": ["end_time"], "forbidden_slots": ["start_time", "province"]},
    })
    args = {"question": "还需要查到哪一天？", "clarification_type": "missing_info",
            "fields": [{"name": "end_time", "label": "结束日期", "type": "date", "required": True}]}
    judge = make_judge()
    output = tmp_path / "partial-answer"
    asyncio.run(run_dataset(
        {"version": 1, "name": "partial-answer", "cases": [case]},
        model=ScriptedModel(responses=[call("ask_clarification", clarify_args()),
                                      call("ask_clarification", args, "call-2"),
                                      call("species_compose", compose_args(), "call-3")]),
        model_name="tested-model", version="test", app_config=config,
        output_dir=output, evaluation={}, judge=judge, schemas=schemas,
    ))
    assert judge.model.ainvoke.await_count == 2
    second_payload = json.loads(judge.model.ainvoke.await_args_list[1].args[0][1].content)
    messages = second_payload["context"]["model_requests"][0]["messages"][0]
    assert any(message["type"] == "tool" and message["name"] == "ask_clarification" for message in messages)
    assert any(message["type"] == "human" and message["content"] == case["steps"][1]["input"] for message in messages)
    grades = json.loads((output / "graded_results.json").read_text())
    assert grades["results"][0]["score"] == 3


def test_offline_grader_command_only_updates_temporary_grades(tmp_path, schemas, monkeypatch):
    from evals.slots import grader

    case = two_step_case()
    record = empty_case(case)
    record["steps"][0] = {**raw_step(call("ask_clarification", clarify_args())), "input": case["steps"][0]["input"]}
    report = {"version": "test", "model": "tested-model", "dataset": {"cases": [case]}, "results": [record]}
    source = tmp_path / "results.json"
    source.write_text(json.dumps(report, ensure_ascii=False))
    before = source.read_bytes()
    judge = make_judge()
    factory = Mock(return_value=judge)
    monkeypatch.setattr(grader, "create_judge", factory)
    monkeypatch.setattr(sys, "argv", ["grader.py", str(source), "--judge-model", "chosen-judge"])
    assert grader.main() == 0
    factory.assert_called_once_with("chosen-judge", report["dataset"])
    assert source.read_bytes() == before
    grade = json.loads(source.with_name("graded_results.json").read_text())
    assert grade["results"][0]["steps"][0]["score"] == 1
    assert grade["results"][0]["steps"][1]["verdict"] == "not_run"
    assert grade["model"] == "tested-model" and grade["judge_model"] == "fake-judge"


@pytest.fixture(scope="module")
def formal_cases(schemas):
    cases = {}
    for path in (Path(__file__).parent / "datasets").glob("*.json"):
        dataset = load_dataset(path, schemas)
        for case in dataset["cases"]:
            cases[case["id"]] = case
    return cases


def expected_call_args(expected):
    """测试模型需要合法的区间ID；评分不限制模型如何命名ID。"""
    arguments = copy.deepcopy(expected["args"])
    for axis in arguments.get("axes", []):
        for index, interval in enumerate(axis["intervals"]):
            interval["id"] = f"{axis['sensor_type']}-{index}"
    return arguments


@pytest.mark.parametrize("case_id, null_slot", [
    ("slots-clarify-r03-humidity-upper-001", "axes.0.intervals.0.upper"),
    ("slots-clarify-r04-humidity-lower-001", "axes.0.intervals.0.lower"),
    ("slots-clarify-r05-temperature-lower-001", "axes.0.intervals.0.lower"),
    ("slots-clarify-r05-humidity-upper-001", "axes.0.intervals.0.upper"),
    ("slots-clarify-r05-correlation-lower-001", "sensor_range.lower"),
    ("slots-clarify-r06-joint-missing-lower-001", "axes.1.intervals.0.lower"),
    ("slots-clarify-r06-temperature-upper-001", "axes.0.intervals.0.upper"),
    ("slots-clarify-r08-joint-missing-upper-001", "axes.1.intervals.0.upper"),
    ("slots-clarify-r08-filter-lower-001", "environment_filters.0.lower"),
])
def test_one_sided_numeric_ranges_query_without_clarification(formal_cases, schemas, case_id, null_slot):
    expected = formal_cases[case_id]["steps"][0]["expected"]
    arguments = expected_call_args(expected)
    container = arguments
    parts = null_slot.split(".")
    for part in parts[:-1]:
        key = int(part) if part.isdigit() else part
        container = container[key]
    assert container[parts[-1]] is None
    judge = make_judge()
    assert check_step(expected, raw_step(call(expected["tool"], arguments)), schemas, judge=judge)["score"] == 1
    judge.model.ainvoke.assert_not_awaited()

    # 不得把未给出的有限边界擅自填成0或100。
    container[parts[-1]] = 0 if parts[-1] == "lower" else 100
    assert check_step(expected, raw_step(call(expected["tool"], arguments)), schemas)["score"] == 0
    assert check_step(expected, raw_step(call("ask_clarification", clarify_args())), schemas)["score"] == 0


@pytest.mark.parametrize("case_id", [
    "slots-complete-r04-humidity-lower-001",
    "slots-complete-r04-upper-inclusion-001",
    "slots-complete-r05-temperature-negative-lower-001",
    "slots-complete-r05-humidity-upper-001",
    "slots-complete-r05-correlation-zero-lower-001",
    "slots-complete-r06-joint-missing-lower-001",
    "slots-complete-r08-filter-lower-001",
    "slots-complete-r08-partial-date-and-upper-001",
])
def test_one_sided_ranges_survive_date_completion(tmp_path, config, schemas, formal_cases, case_id):
    case = formal_cases[case_id]
    responses = []
    for index, step in enumerate(case["steps"]):
        expected = step["expected"]
        if expected["action"] == "clarification":
            assert set(expected["required_slots"]) <= {"start_time", "end_time"}
            fields = [{"name": slot, "label": "开始日期" if slot == "start_time" else "结束日期", "type": "date"}
                      for slot in expected["required_slots"]]
            arguments = {"question": "请补充查询日期。", "clarification_type": "missing_info", "fields": fields}
        else:
            arguments = expected_call_args(expected)
        responses.append(call(expected["tool"], arguments, f"call-{index}"))

    judge = make_judge()
    directory = tmp_path / "one-sided-dates"
    report = asyncio.run(run_dataset(
        {"version": 1, "name": "one-sided-dates", "cases": [case]},
        model=ScriptedModel(responses=responses), model_name="fake", version="offline",
        app_config=config, output_dir=directory, evaluation={}, judge=judge, schemas=schemas,
    ))
    grade = json.loads((directory / "graded_results.json").read_text())["results"][0]
    assert grade["score"] == grade["max_score"] == len(case["steps"])
    assert report["dataset"]["cases"][0] == case
    assert grade == check_report(report, schemas)["results"][0]
    assert judge.model.ainvoke.await_count == len(case["steps"]) - 1


def test_only_actual_numeric_ambiguities_still_require_bounds(formal_cases, schemas):
    needs_bounds = set()
    for case in formal_cases.values():
        assert "先确认另一侧；只有用户明确不设限制" not in case.get("notes", "")
        for step in case["steps"]:
            slots = step["expected"].get("required_slots", [])
            if any("lower" in slot or "upper" in slot for slot in slots):
                needs_bounds.add(case["id"])
    assert needs_bounds == {
        "slots-clarify-r07-both-humidity-bounds-001",
        "slots-clarify-r07-second-interval-undecided-001",
        "slots-complete-r06-second-interval-lower-001",
        "slots-context-r05-bound-becomes-undecided-001",
        "slots-context-r08-upper-becomes-undecided-001",
    }
    overlap = formal_cases["slots-complete-r06-second-interval-lower-001"]
    arguments = expected_call_args(overlap["steps"][1]["expected"])
    arguments["axes"][0]["intervals"][1]["lower"] = None
    with pytest.raises(ValueError, match="重叠"):
        schemas["environment_distribution"].model_validate(arguments)

    date_only = formal_cases["slots-clarify-r08-date-and-humidity-upper-001"]["steps"][0]["expected"]
    assert date_only["required_slots"] == ["end_time"]
    assert "humidity_upper" in date_only["forbidden_slots"]
