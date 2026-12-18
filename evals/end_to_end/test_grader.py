"""验证裁判输入、输出校验、复核清单和初判口径，不请求真实模型。"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.end_to_end import run
from evals.end_to_end.grader import FAILURE_REASONS, PROMPT_PATH, grade_case, summarize, validate_grade

PASS = {"score": 1, "reason": "已给出正确数量。", "failed_turn": None, "failure_reasons": []}
FAIL = {"score": 0, "reason": "查询广州却回答深圳，且编造同比。", "failed_turn": 1,
        "failure_reasons": ["查询条件错误", "事实编造"]}
SETTINGS = {"timeout": 5, "concurrency": 2, "as_of": run.AS_OF.isoformat(), "rules": [],
            "judge_prompt": PROMPT_PATH.read_text(encoding="utf-8")}


def sample(key="3.1-05"):
    case = {"id": key, "category": "数据基础查询", "mode": "单轮",
            "scoring_criteria": "给出深圳近7天监测总只数", "required": {"监测只数": 5219}, "evidence": {}}
    turn = {"question_number": 1, "user": "深圳市最近7天监测了多少只蚊虫？",
            "assistant": "深圳市监测到5219只，同比增长20%。", "clarification": None,
            "expected_action": "answer", "artifacts": [],
            "tool_evidence": [{"tool_calls": [{"name": "species_compose", "args": {"city": "广州市"}}]}]}
    record = {"id": key, "turns": [turn], "execution_status": "completed", "reason": None}
    return case, record


@pytest.mark.parametrize("change", [
    {"score": True}, {"score": 0.0}, {"score": 2}, {"reason": " "}, {"failed_turn": True},
    {"failed_turn": 0}, {"failed_turn": 2}, {"failure_reasons": []}, {"failure_reasons": ["重复"]},
    {"failure_reasons": ["数据错误", "数据错误"]}, {"other": 1}, {"score": 1},
])
def test_invalid_verdicts(change):
    _, record = sample()
    with pytest.raises(ValueError):
        validate_grade(dict(FAIL, **change), record)


def test_grade_payload_and_original_response():
    case, record = sample()
    judge = AsyncMock()
    raw = json.dumps(FAIL, ensure_ascii=False)
    judge.ainvoke.return_value = AIMessage(content=raw)
    grade = asyncio.run(grade_case(case, record, judge, SETTINGS))
    assert grade["grade"] == FAIL
    assert grade["attempts"][0]["response"]["content"] == raw
    system, user = judge.ainvoke.await_args.args[0]
    assert all(label in system.text for label in FAILURE_REASONS)
    assert "Markdown 表格必须独立答全" in system.text
    payload = json.loads(user.text)
    assert payload["required"] == case["required"]
    assert payload["turns"][0]["tool_evidence"] == record["turns"][0]["tool_evidence"]
    assert "recognition" not in payload["turns"][0]


def test_clarification_and_chart_cannot_replace_answer():
    case, record = sample()
    turn = record["turns"][0]
    question = dict(turn, assistant="", expected_action="clarify_parameters", clarification={"question": "哪段时间？"})
    record["turns"].insert(0, question)
    assert validate_grade(PASS, record) == PASS
    turn["assistant"] = ""
    turn["artifacts"] = [{"artifact_type": "chart", "data": {"rows": [5219]}}]
    with pytest.raises(ValueError, match="图表"):
        validate_grade(PASS, record)
    turn["assistant"] = "只回答总量，详见图表。"
    judge = AsyncMock()
    verdict = dict(FAIL, reason="文字缺少每日只数。", failed_turn=2, failure_reasons=["必答内容缺失"])
    judge.ainvoke.return_value = AIMessage(content=json.dumps(verdict))
    case.update(scoring_criteria="列出每日只数", required={"逐日只数": {"2026-12-11": 5219}})
    result = asyncio.run(grade_case(case, record, judge, SETTINGS))
    assert result["grade"] == verdict
    turns = json.loads(judge.ainvoke.await_args.args[0][-1].text)["turns"]
    assert [t["turn"] for t in turns] == [1, 2]
    assert turns[1]["artifacts"] == turn["artifacts"]


def test_rule_violation_and_unavailable():
    case, record = sample()
    record.update(execution_status="rule_violation", reason="重复询问日期")
    with pytest.raises(ValueError, match="追问"):
        validate_grade(PASS, record)
    grade = dict(FAIL, failure_reasons=["追问错误"], reason="重复追问日期")
    assert validate_grade(grade, record) == grade
    record.update(execution_status="error", reason="超时")
    judge = AsyncMock()
    result = asyncio.run(grade_case(case, record, judge, SETTINGS))
    judge.ainvoke.assert_not_awaited()
    metrics, review = summarize([result])
    assert result["grade"] is None and result["judge_status"] == "skipped"
    assert metrics["总体"]["success_rate_percent"] is None
    assert not review


def test_review_and_metrics(monkeypatch, tmp_path):
    cases = [sample(str(i))[0] for i in range(4)]
    cases[1]["mode"] = "多轮"
    output = tmp_path / "run"

    async def execute(case, *args):
        _, record = sample(case["id"])
        if case["id"] == "3":
            record.update(execution_status="error", reason="超时")
        return record

    async def reply(messages):
        key = json.loads(messages[1].text)["id"]
        assert (output / "数据基础查询" / f"{key}.json").exists()
        text = {"0": json.dumps(PASS), "1": json.dumps(FAIL), "2": "无效 JSON"}[key]
        return AIMessage(content=text)

    monkeypatch.setattr(run, "execute_case", execute)
    judge = AsyncMock()
    judge.ainvoke.side_effect = reply
    summary = asyncio.run(run.run_selection(cases, None, None, output, SETTINGS, judge=judge))
    assert judge.ainvoke.await_count == 3
    metrics = summary["initial_metrics"]
    assert metrics["总体"] == {"total": 4, "assessable": 2, "passed": 1, "failed": 1,
                             "unassessable": 2, "success_rate_percent": 50}
    assert metrics["单轮"]["success_rate_percent"] == 100
    assert metrics["多轮"]["success_rate_percent"] == 0
    assert metrics["failure_counts"] == {"查询条件错误": 1, "事实编造": 1}
    assert metrics["unassessable_ids"] == ["2", "3"]
    item, = json.loads((output / "review.json").read_text())
    assert item["id"] == "1" and item["original_grade"] == FAIL
    assert item["review_score"] is None and (output / item["answer_path"]).exists()
    error = json.loads((output / "grades/数据基础查询/2.json").read_text())
    assert error["judge_status"] == "judge_error" and error["grade"] is None
    assert error["attempts"][0]["response"]["content"] == "无效 JSON"
