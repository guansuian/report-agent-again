"""只替换模型，使用项目真实 Agent 图、中间件、业务工具和本地 Mock。"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.config.app_config import get_app_config
from evals.end_to_end import run
from evals.end_to_end.generate_answers import generate
from evals.end_to_end.mock.client import MockClient


class ScriptedModel(FakeMessagesListChatModel):
    seen: list = []

    def bind_tools(self, tools, **kwargs):
        return self

    async def _agenerate(self, messages, **kwargs):
        self.seen.append(messages)
        return await super()._agenerate(messages, **kwargs)


@pytest.fixture(scope="module")
def cases():
    return {c["id"]: c for c in generate()["cases"]}


@pytest.fixture(scope="module")
def client():
    with MockClient() as mock:
        yield mock


def call(name, args, identity):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": identity}])


def date_form(identity="date", names=("start_time", "end_time")):
    fields = [{"name": name, "type": "date", "label": name, "required": True} for name in names]
    return call("ask_clarification", {"question": "查询哪段时间？", "fields": fields,
                                     "clarification_type": "missing_info"}, identity)


def audit(ok=True):
    return AIMessage(content=json.dumps({"reasonable": ok, "reason": "合理" if ok else "追问内容不符"}))


def intent_card():
    return call("ask_clarification", {
        "question": "您想查什么？如果查监测量也可提供日期。",
        "clarification_type": "ambiguous_requirement",
        "options": ["监测数量", "设备状态"],
    }, "device-intent")


def offline_judge():
    judge = AsyncMock()
    verdict = {"score": 1, "reason": "模拟裁判通过", "failed_turn": None, "failure_reasons": []}
    judge.ainvoke.return_value = AIMessage(content=json.dumps(verdict))
    return judge


def settings():
    return {"timeout": 10, "concurrency": 2, "as_of": run.AS_OF.isoformat(),
            "rules": [], "clarification_prompt": run.CLARIFICATION_PATH.read_text(encoding="utf-8"),
            "judge_prompt": run.PROMPT_PATH.read_text(encoding="utf-8")}


def simulate(case, client, replies, decisions):
    model = ScriptedModel(responses=replies)
    auditor = AsyncMock()
    auditor.ainvoke.side_effect = decisions
    config = get_app_config()
    enabled = config.memory.enabled
    agent = run.build_agent(config, model)
    record = asyncio.run(run.execute_case(case, agent, auditor, client, settings()))
    assert config.memory.enabled == enabled
    assert len(model.seen) == len(replies)
    assert auditor.ainvoke.await_count == len(decisions)
    return record, model.seen, auditor


def test_real_tool_and_chart_without_memory(cases, client):
    query = {"city": "深圳市", "sex": "female", "species": "白纹伊蚊",
             "start_time": "2026-12-11", "end_time": "2026-12-17"}
    record, seen, _ = simulate(cases["3.1-10"], client, [
        call("species_compose", query, "query"), AIMessage(content="监测到 1089 只。"),
    ], [])
    assert record["execution_status"] == "completed", record["reason"]
    assert any("2026-12-17 15:00:00" in m.text for m in seen[0])
    assert [m.text for m in seen[0] if isinstance(m, HumanMessage)] == [cases["3.1-10"]["dialogue"][0]["user"]]
    assert all("1089" not in m.text for m in seen[0])
    turn, = record["turns"]
    assert turn["assistant"] == "监测到 1089 只。"
    assert turn["artifacts"][0]["data"]["rows"][0]["count"] == 1089
    assert json.loads(turn["tool_evidence"][1]["result"])["total_count"] == 1089


@pytest.mark.parametrize("question", [
    "您想按哪个指标比较广东各城市？",
    "您想按哪个指标比较广东各城市？另外如果查蚊虫监测数量，请一并告诉我时间范围。",
])
def test_city_intent_and_followup_are_isolated(cases, client, question):
    case = cases["4-05"]
    card = call("ask_clarification", {
        "question": question, "clarification_type": "ambiguous_requirement",
        "options": ["蚊虫监测总量", "设备数量", "生境相关监测"],
    }, "city-intent")
    record, seen, auditor = simulate(case, client, [
        card, AIMessage(content="深圳市"), AIMessage(content="南山区"),
    ], [audit()])
    assert record["execution_status"] == "completed", record["reason"]
    assert [t["question_number"] for t in record["turns"]] == [1, 1, 2]
    assert [m.text for m in seen[0] if isinstance(m, HumanMessage)] == ["广东哪个城市最多？"]
    form = record["turns"][0]["clarification"]
    response = seen[1][-1].additional_kwargs["human_input_response"]
    assert response["request_id"] == form["request_id"]
    assert response["value"] == "最近7天的蚊虫监测总量。"
    assert "human_input_response" not in seen[2][-1].additional_kwargs
    assert seen[2][-1].text == "深圳哪个区最多？"
    assert any(m.text == "深圳市" for m in seen[2])
    first_history = auditor.ainvoke.await_args_list[0].args[0][-1].text
    assert json.loads(first_history)["expected_action"] == "clarify_intent"
    assert "最近7天" not in first_history and "深圳哪个区最多" not in first_history
    judge = offline_judge()
    asyncio.run(run.grade_case(case, record, judge, settings()))
    payload = json.loads(judge.ainvoke.await_args.args[0][-1].text)
    assert payload["required"] == {"第一轮城市": "深圳市", "第二轮区县": "南山区"}


def test_city_metric_and_dates_form_uses_script_text(cases, client):
    card = call("ask_clarification", {
        "question": "您想比较广东省各城市的什么指标最多？另外请告诉我查询的时间范围。",
        "clarification_type": "ambiguous_requirement",
        "fields": [
            {"name": "metric", "label": "统计指标", "type": "select", "required": True,
             "options": ["蚊虫监测总量", "设备平均监测数量"]},
            {"name": "start_time", "label": "开始日期", "type": "date", "required": True},
            {"name": "end_time", "label": "结束日期", "type": "date", "required": True},
        ],
    }, "city-form")
    record, seen, _ = simulate(cases["4-05"], client, [
        card, AIMessage(content="深圳市"), AIMessage(content="南山区"),
    ], [audit()])
    assert record["execution_status"] == "completed", record["reason"]
    request = record["turns"][0]["clarification"]
    assert request["input_mode"] == "form"
    reply = seen[1][-1]
    response = reply.additional_kwargs["human_input_response"]
    assert response["request_id"] == request["request_id"]
    assert response["response_kind"] == "text"
    assert reply.text == response["value"] == "最近7天的蚊虫监测总量。"
    assert "hide_from_ui" not in reply.additional_kwargs
    assert seen[2][-1].text == "深圳哪个区最多？"
    assert "human_input_response" not in seen[2][-1].additional_kwargs


def test_date_form_reply(cases, client):
    record, seen, _ = simulate(cases["3.3-10"], client, [date_form(), AIMessage(content="25.19%")], [audit()])
    assert record["execution_status"] == "completed"
    response = seen[1][-1].additional_kwargs["human_input_response"]
    assert response["request_id"] == record["turns"][0]["clarification"]["request_id"]
    assert seen[1][-1].text == response["value"] == "最近7天"


@pytest.mark.parametrize("key, replies, decisions", [
    ("4-05", [AIMessage(content="深圳市")], []),
    ("4-05", [date_form()], [audit(False)]),
    ("4-05", [intent_card(), date_form()], [audit()]),
    ("3.1-10", [date_form()], []),
    ("3.5-01", [date_form(), date_form("again")], [audit()]),
    ("3.5-07", [AIMessage(content="请提供起止日期")], []),
    ("4-01", [AIMessage(content="广东8028只"), date_form()], []),
    ("4-07", [AIMessage(content="您想查什么？")], []),
    ("4-07", [AIMessage(content="这台设备在线。")], []),
    ("4-07", [date_form()], [audit(False)]),
    ("4-07", [intent_card(), date_form()], [audit()]),
    ("3.8-01", [intent_card()], []),
    ("3.4-07", [date_form("start", ["start_time"])], [audit(False)]),
])
def test_stop_on_rule_violation(cases, client, key, replies, decisions):
    case = cases[key]
    record, _, auditor = simulate(case, client, replies, decisions)
    assert record["execution_status"] == "rule_violation", record["reason"]
    result = asyncio.run(run.grade_case(case, record, auditor, settings()))
    assert result["grade"]["score"] == 0
    assert result["grade"]["failed_turn"] == len(replies)
    assert result["grade"]["failure_reasons"] == ["追问错误"]
    assert auditor.ainvoke.await_count == len(decisions)


@pytest.mark.parametrize("raw", ["???", '{"reasonable": 1, "reason": "ok"}', '{"reasonable": true}'])
def test_audit_error_is_not_a_grade(cases, client, raw):
    case = cases["4-07"]
    record, _, judge = simulate(case, client, [intent_card()], [AIMessage(content=raw)])
    assert record["execution_status"] == "error"
    check = record["turns"][0]["clarification_check"]
    assert check["attempts"][0]["response"]["content"] == raw
    result = asyncio.run(run.grade_case(case, record, judge, settings()))
    assert result["grade"] is None


def test_selection_and_isolation(cases, client, tmp_path):
    data = {"cases": list(cases.values())}
    selected = run.select_cases(data, 0, "数据基础查询")
    assert [c["id"] for c in selected] == ["3.1-05", "3.1-10", "4-01"]
    with pytest.raises(ValueError):
        run.select_cases(data, 1, None)
    with pytest.raises(ValueError):
        run.select_cases({"cases": [dict(selected[0], scenario="environment_correlation")]}, 0, None)
    model = ScriptedModel(responses=[AIMessage(content="已作答")])
    graph = run.build_agent(get_app_config(), model)
    pair = ["4-07", "3.8-01"]
    assert [c["id"] for c in run.select_cases(data, 0, None, pair)] == pair
    with pytest.raises(ValueError, match="找不到"):
        run.select_cases(data, 0, None, ["4-07", "unknown"])
    folder = tmp_path / "run"
    summary = asyncio.run(run.run_selection(selected, graph, client, folder,
                                            settings(), judge=offline_judge()))
    assert summary["execution_counts"] == {"completed": 3}
    records = [json.loads(p.read_text()) for p in folder.glob("*/*.json")]
    assert len({r["thread_id"] for r in records}) == 3
    assert len(model.seen) == 4
    for messages in model.seen:
        questions = [m.text for m in messages if isinstance(m, HumanMessage)]
        if questions[-1] == "那福建呢？":
            assert questions == [t["user"] for t in cases["4-01"]["dialogue"]]
        else:
            assert len(questions) == 1


def test_dynamic_concurrency(monkeypatch, cases, tmp_path):
    started = []
    gate = asyncio.Event()

    async def execute(case, *args):
        started.append(case["id"])
        if len(started) == 3:
            assert (tmp_path / "out/数据基础查询/3.1-10.json").exists()
            assert (tmp_path / "out/grades/数据基础查询/3.1-10.json").exists()
            gate.set()
        return {"execution_status": "completed"}

    async def grade(case, *args):
        if case["id"] == "3.1-05":
            await asyncio.wait_for(gate.wait(), 2)
        return {"id": case["id"], "mode": case["mode"], "grade": {"score": 1}}

    monkeypatch.setattr(run, "execute_case", execute)
    monkeypatch.setattr(run, "grade_case", grade)
    asyncio.run(run.run_selection(list(cases.values())[:3], None, None, tmp_path / "out",
                                  settings(), judge=None))
    assert started == ["3.1-05", "3.1-10", "4-01"]


def test_offline_batch_zero(monkeypatch, tmp_path):
    data = generate()
    path = tmp_path / "reference_answers.json"
    run.save_json(path, data)
    questions = set()
    replies = []
    grades = []
    for case in data["cases"]:
        for turn in case["dialogue"]:
            action = turn["expected_action"]
            if action == "answer":
                replies.append(AIMessage(content="模拟业务回答"))
            else:
                questions.add(turn["user"])
                replies.append(date_form() if action == "clarify_parameters" else intent_card())
                grades.append(audit())
        grades.append(offline_judge().ainvoke.return_value)
    model = ScriptedModel(responses=replies)
    judge = AsyncMock()
    judge.ainvoke.side_effect = grades
    models = iter([model, judge])

    def offline_model(name, **kwargs):
        assert name == "deepseek-flash" and kwargs["max_retries"] == 0
        return next(models)

    monkeypatch.setattr(run, "OUTPUT", path)
    monkeypatch.setattr(run, "create_chat_model", offline_model)
    monkeypatch.setattr(sys, "argv", ["run.py", "--batch", "0", "--concurrency", "1"])
    run.main()
    folder, = (tmp_path / "runs").iterdir()
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["mode_counts"] == {"单轮": 17, "多轮": 7}
    assert summary["execution_counts"] == {"completed": 24}
    assert summary["evaluation"]["memory"] is False
    assert summary["evaluation"]["judge_model"] == "deepseek-flash"
    assert summary["initial_metrics"]["总体"]["assessable"] == 24
    assert judge.ainvoke.await_count == 24 + 6
    assert len(list((folder / "grades").glob("*/*.json"))) == 24
    assert json.loads((folder / "review.json").read_text()) == []
    assert len(model.seen) == 32
    records = [json.loads(file.read_text()) for file in folder.glob("*/*.json")]
    assert len(records) == len({r["thread_id"] for r in records}) == 24
    assert {r["turns"][0]["user"] for r in records if r["turns"][0]["clarification"]} == questions

    path.write_text("{}")
    with pytest.raises(SystemExit):
        run.main()
    assert len(model.seen) == 32


def test_date_reply_does_not_add_gender_filter(cases, client):
    fields = [{"name": "start_time", "type": "date"}, {"name": "end_time", "type": "date"},
              {"name": "gender", "type": "select", "options": ["不限制", "雌性", "雄性"]}]
    args = {"question": "哪段时间和什么性别？", "fields": fields, "clarification_type": "missing_info"}
    asked = audit()
    record, seen, _ = simulate(cases["3.3-10"], client, [
        call("ask_clarification", args, "mixed"), AIMessage(content="约 25%"),
    ], [asked])
    assert record["execution_status"] == "completed", record["reason"]
    assert seen[1][-1].text == "最近7天"
    fields[-1]["required"] = True
    fields[-1]["options"] = ["雌性", "雄性"]
    record, _, _ = simulate(cases["3.3-10"], client, [call("ask_clarification", args, "mixed")], [audit(False)])
    assert record["execution_status"] == "rule_violation"


@pytest.mark.parametrize("mode", ["choice_with_other", "free_text"])
def test_device_intent_uses_second_question_once(cases, client, mode):
    case = cases["4-07"]
    question, followup = [step["user"] for step in case["dialogue"]]
    first = intent_card()
    if mode == "free_text":
        del first.tool_calls[0]["args"]["options"]
    record, seen, auditor = simulate(case, client, [
        first, AIMessage(content="星尘X2-0543 最近7天监测到 932 只。"),
    ], [audit()])
    assert record["execution_status"] == "completed", record["reason"]
    assert [t["user"] for t in record["turns"]] == [question, followup]
    assert [t["question_number"] for t in record["turns"]] == [1, 2]
    assert [m.text for m in seen[-1] if isinstance(m, HumanMessage)] == [question, followup]
    intent = case["dialogue"][0]["user_intent"]
    assert all(followup not in m.text and intent not in m.text for m in seen[0])
    _, history = auditor.ainvoke.await_args.args[0]
    assert intent in history.text and followup not in history.text and "932" not in history.text
    request = record["turns"][0]["clarification"]
    response = seen[1][-1].additional_kwargs["human_input_response"]
    assert request["input_mode"] == mode
    assert response["request_id"] == request["request_id"]
    assert response["value"] == followup and response["response_kind"] == "text"
    judge = offline_judge()
    grade = asyncio.run(run.grade_case(case, record, judge, settings()))
    assert grade["grade"]["score"] == 1
    payload = json.loads(judge.ainvoke.await_args.args[0][-1].text)
    assert payload["required"] == {"第二轮监测只数": 932}
    assert "第一轮设备信息" in payload["evidence"]


def test_answer_before_intent_is_visible_to_auditor(cases, client):
    first = intent_card()
    first.content = "设备在线，部署在深圳。"
    record, _, auditor = simulate(cases["4-07"], client, [first], [audit(False)])
    assert record["execution_status"] == "rule_violation"
    assert first.text in auditor.ainvoke.await_args.args[0][-1].text


def test_optional_suggestion_does_not_start_audit(cases, client):
    reply = AIMessage(content="已完成分析。还要看看上个月吗？")
    record, _, _ = simulate(cases["3.8-01"], client, [reply], [])
    assert record["execution_status"] == "completed"
    assert record["turns"][0]["clarification"] is None


def test_intent_form_with_optional_dates(cases, client):
    fields = [{"name": "intent", "type": "text", "required": True},
              {"name": "start_time", "type": "date"}, {"name": "end_time", "type": "date"}]
    first = call("ask_clarification", {"question": "想查什么？可同时提供日期。",
                "clarification_type": "ambiguous_requirement", "fields": fields}, "intent")
    record, seen, _ = simulate(cases["4-07"], client, [first, AIMessage(content="932只。")], [audit()])
    assert record["execution_status"] == "completed"
    response = seen[1][-1].additional_kwargs["human_input_response"]["value"]
    assert response == seen[1][-1].text == "它最近7天监测了多少只？"
