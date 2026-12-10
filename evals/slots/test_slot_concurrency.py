"""按输入返回固定回答，验证并发不改变请求、判分和产物。"""

import asyncio
import copy
import json
import re
import sys
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from core.config.app_config import ModelConfig
from evals.slots import run as runner
from evals.slots.summarize import read_run, value_hash
from evals.slots.test_slots_eval import (
    ScriptedModel, call, clarify_args, clarify_expected, compose_args,
    compose_expected, config, make_judge, schemas,
)


class InputModel(ScriptedModel):
    """回答取决于本题输入，不依赖各题请求到达的先后顺序。"""

    model_name: str = "fake"
    active: int = 0
    peak: int = 0
    hold: bool = False
    cancelled: int = 0
    _two_started: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

    async def _agenerate(self, messages, **kwargs):
        first_input = next(message.content for message in messages if isinstance(message, HumanMessage))
        case_id = first_input.split()[0]
        self.active += 1
        self.peak = max(self.peak, self.active)
        if self.active == 2:
            self._two_started.set()
        try:
            if self.hold:
                await asyncio.Event().wait()
            # 第一题故意慢一些，让完成顺序与题库顺序不同。
            await asyncio.sleep(0.03 if case_id == "case-0" else 0.002)
            latest = messages[-1]
            if isinstance(latest, ToolMessage):
                response = AIMessage(content="固定工具结果：100只。")
            elif latest.content.endswith("second"):
                province = "福建省" if case_id == "case-3" else "广东省"
                response = call("species_compose", compose_args(province), f"{case_id}-second")
            elif case_id in {"case-2", "case-3"}:
                response = call("species_compose", compose_args(), f"{case_id}-first")
            else:
                response = call("ask_clarification", clarify_args(), f"{case_id}-first")
            return ChatResult(generations=[ChatGeneration(message=response)])
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.active -= 1


def selection():
    datasets = {}
    catalog = []
    for layer, numbers in (("completion_cases", (0, 1)), ("context_update_cases", (2, 3))):
        cases = []
        for number in numbers:
            case_id = f"case-{number}"
            first = {"input": f"{case_id} first", "expected": clarify_expected()}
            second = {"input": f"{case_id} second", "expected": compose_expected()}
            if number == 3:
                first.update(expected=compose_expected(), tool_result="固定工具结果：100只。")
                second["expected"] = compose_expected("福建省")
            case = {"id": case_id, "category": layer, "batch": 0, "steps": [first, second]}
            cases.append(case)
            catalog.append({"id": case_id, "layer": layer, "category": layer,
                            "batch": 0, "case_sha256": value_hash(case)})
        datasets[layer] = {"version": 1, "name": layer, "cases": cases}
    return datasets, catalog, {"layers": list(datasets), "batches": None, "case_id": None}


def options(path, config, schemas, model):
    judge = make_judge()
    return dict(evaluation={"model": "fake", **judge.metadata()}, output_dir=path, model=model,
                model_name="fake", version="offline", app_config=config, schemas=schemas, judge=judge)


def normalize(value):
    """仅忽略运行时间和框架随机 ID，保留题目 ID、消息、参数及全部字段结构。"""
    if isinstance(value, dict):
        return {key: None if key in {"started_at", "finished_at", "duration_seconds"} else normalize(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [normalize(item) for item in value]
    if isinstance(value, str):
        return re.sub(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", "RUNTIME_ID", value)
    return value


def test_serial_and_concurrent_runs_have_identical_inputs_and_outputs(tmp_path, config, schemas, capsys):
    datasets, catalog, selected = selection()
    original_inputs = copy.deepcopy(datasets)
    snapshots = []
    for concurrency in (1, 2, 50):
        model = InputModel(responses=[])
        directory = tmp_path / str(concurrency)
        run_options = options(directory, config, schemas, model)
        # 同时检查不传参数时采用已确认的默认并发数。
        if concurrency != 50:
            run_options["concurrency"] = concurrency
        asyncio.run(runner.run_selection(datasets, catalog, selected, **run_options))
        assert model.peak == min(concurrency, 4)
        assert model.active == 0
        assert datasets == original_inputs
        lines = capsys.readouterr().out.splitlines()
        assert [line.split(":")[0] for line in lines] == [f"case-{i}" for i in range(4)]

        summary, records = read_run(directory)
        assert summary["metrics"]["overall"]["passed"] == 3
        assert summary["metrics"]["overall"]["failed"] == 1
        for case_id, item in records.items():
            raw_report = json.loads(item["raw_path"].read_text())
            raw = next(record for record in raw_report["results"] if record["id"] == case_id)
            assert raw["id"] == case_id
            for step in raw["steps"]:
                requests = json.dumps(step["model_requests"], ensure_ascii=False)
                assert all(other == case_id or other not in requests for other in records)
        files = {str(path.relative_to(directory)): normalize(json.loads(path.read_text()))
                 for path in directory.rglob("*.json")}
        snapshots.append(files)
    assert snapshots[0] == snapshots[1] == snapshots[2]


def test_next_batch_waits_for_all_cases_in_previous_batch(tmp_path, config, schemas, monkeypatch):
    completed = set()
    original = runner.run_case

    async def checked_case(case, *args, **kwargs):
        if case["id"] in {"case-2", "case-3"}:
            assert {"case-0", "case-1"} <= completed
        result = await original(case, *args, **kwargs)
        completed.add(case["id"])
        return result

    monkeypatch.setattr(runner, "run_case", checked_case)
    datasets, catalog, selected = selection()
    asyncio.run(runner.run_selection(
        datasets, catalog, selected, concurrency=2,
        **options(tmp_path / "batches", config, schemas, InputModel(responses=[])),
    ))
    assert completed == {f"case-{number}" for number in range(4)}


@pytest.mark.parametrize("interrupt", ["cancel", "exception"])
def test_interruption_stops_active_tasks_and_preserves_records(tmp_path, config, schemas, monkeypatch, interrupt):
    datasets, catalog, selected = selection()
    model = InputModel(responses=[], hold=True)
    directory = tmp_path / interrupt
    if interrupt == "exception":
        original = runner.run_case

        async def fail_one_case(case, *args, **kwargs):
            if case["id"] == "case-2":
                await model._two_started.wait()
                raise RuntimeError("offline unexpected error")
            return await original(case, *args, **kwargs)

        monkeypatch.setattr(runner, "run_case", fail_one_case)

    async def run_and_interrupt():
        task = asyncio.create_task(runner.run_selection(
            datasets, catalog, selected, concurrency=3, **options(directory, config, schemas, model),
        ))
        await asyncio.wait_for(model._two_started.wait(), timeout=2)
        if interrupt == "cancel":
            task.cancel()
        expected = asyncio.CancelledError if interrupt == "cancel" else RuntimeError
        with pytest.raises(expected):
            await asyncio.wait_for(task, timeout=2)
        assert model.active == 0
        assert model.cancelled >= 2
        saved = {path: path.read_bytes() for path in directory.rglob("*.json")}
        await asyncio.sleep(0)
        assert all(path.read_bytes() == content for path, content in saved.items())

    asyncio.run(run_and_interrupt())
    assert json.loads((directory / "summary.json").read_text())["status"] == "interrupted"
    for path in directory.glob("*/results.json"):
        assert all(item["status"] != "running" for item in json.loads(path.read_text())["results"])


@pytest.mark.parametrize("value", ["0", "-1", "invalid"])
def test_invalid_concurrency_rejected_before_model_creation(tmp_path, monkeypatch, value):
    create_model = Mock(side_effect=AssertionError("不应创建模型"))
    monkeypatch.setattr(runner, "create_chat_model", create_model)
    monkeypatch.setattr(sys, "argv", ["run.py", "--version", "offline", "--concurrency", value,
                                      "--output-dir", str(tmp_path / "unused")])
    with pytest.raises(SystemExit):
        runner.main()
    create_model.assert_not_called()
    assert not (tmp_path / "unused").exists()


@pytest.mark.parametrize("concurrency", [None, 1, 2])
def test_cli_accepts_original_command_and_optional_concurrency(tmp_path, config, schemas, monkeypatch, concurrency):
    model = InputModel(responses=[])
    config.models = [ModelConfig(name="fake", api_key="unused"), ModelConfig(name="fake-judge", api_key="unused")]
    monkeypatch.setattr(runner, "select_datasets", lambda *args, **kwargs: selection())
    monkeypatch.setattr(runner, "get_app_config", lambda: config)
    monkeypatch.setattr(runner, "create_chat_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(runner, "create_judge", lambda *args, **kwargs: make_judge())
    command = ["run.py", "--version", "offline", "--model", "fake", "--judge-model", "fake-judge",
               "--output-dir", str(tmp_path / "cli")]
    if concurrency is not None:
        command.extend(["--concurrency", str(concurrency)])
    monkeypatch.setattr(sys, "argv", command)
    assert runner.main() == 0
    assert model.peak == (4 if concurrency is None else concurrency)
    summary, _ = read_run(tmp_path / "cli")
    assert summary["metrics"]["overall"]["total_cases"] == 4
