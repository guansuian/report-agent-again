"""批次筛选、真实假模型执行及跨运行合并；不调用网络模型。"""

import asyncio
import json
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

from evals.slots.run import LAYERS, evaluation_metadata, load_dataset, run_selection, select_datasets
from evals.slots.summarize import file_hash, merge_runs, read_json, read_run, refresh_run, value_hash, write_json
from evals.slots.test_slots_eval import ScriptedModel, call, compose_args, compose_expected, config, schemas
from core.config.app_config import ModelConfig


DATASETS = Path(__file__).parent / "datasets"


def test_formal_catalog_and_batch_selection(schemas):
    selected, catalog, selection = select_datasets(DATASETS, schemas)
    assert set(selected) == set(LAYERS)
    assert len(catalog) == len({item["id"] for item in catalog}) == 148
    assert Counter(item["batch"] for item in catalog) == {0: 68, **{batch: 10 for batch in range(1, 9)}}
    for batch, count in [(0, 68), (1, 10), (8, 10)]:
        selected, _, _ = select_datasets(DATASETS, schemas, batches=[batch])
        assert sum(len(data["cases"]) for data in selected.values()) == count
    selected, _, _ = select_datasets(DATASETS, schemas, batches=[0, 1, 1])
    assert sum(len(data["cases"]) for data in selected.values()) == 78
    assert not list(Path(__file__).parent.glob("datasets_*"))
    assert len(list(DATASETS.glob("*.json"))) == 5


def test_layer_batch_and_id_are_intersection(schemas):
    selected, catalog, _ = select_datasets(DATASETS, schemas)
    item = next(item for item in catalog if item["layer"] == "completion_cases" and item["batch"] == 8)
    selected, _, _ = select_datasets(DATASETS, schemas, layers=["completion_cases"], batches=[8], case_id=item["id"])
    assert list(selected) == ["completion_cases"]
    assert [case["id"] for case in selected["completion_cases"]["cases"]] == [item["id"]]
    with pytest.raises(ValueError, match="没有题目"):
        select_datasets(DATASETS, schemas, layers=["basic_extraction_cases"], case_id=item["id"])


@pytest.mark.parametrize("options", [{"batches": [-1]}, {"batches": [99]}, {"batches": [True]},
                                     {"layers": ["sample_cases"]}, {"case_id": "missing"}])
def test_invalid_selection_is_rejected(schemas, options):
    with pytest.raises(ValueError):
        select_datasets(DATASETS, schemas, **options)


def test_duplicate_ids_across_files_and_missing_batch(tmp_path, schemas):
    for layer in LAYERS:
        data = read_json(DATASETS / f"{layer}.json")
        write_json(tmp_path / f"{layer}.json", data)
    path = tmp_path / f"{LAYERS[0]}.json"
    data = read_json(path)
    data["cases"][0]["id"] = read_json(tmp_path / f"{LAYERS[1]}.json")["cases"][0]["id"]
    write_json(path, data)
    with pytest.raises(ValueError, match="跨类别重复"):
        select_datasets(tmp_path, schemas)
    del data["cases"][0]["batch"]
    write_json(path, data)
    with pytest.raises(ValueError, match="batch"):
        load_dataset(path, schemas)


def small_catalog():
    cases = [{"id": f"case-{batch}", "category": "基础参数提取", "batch": batch,
              "steps": [{"input": "查询广东省2026年11月1日至7日总量。", "expected": compose_expected()}]}
             for batch in range(2)]
    catalog = [{"id": case["id"], "layer": "basic_extraction_cases", "category": case["category"],
                "batch": case["batch"], "case_sha256": value_hash(case)} for case in cases]
    return cases, catalog


def make_run(path, batches, config, schemas, *, wrong=False):
    cases, catalog = small_catalog()
    selected = [case for case in cases if case["batch"] in batches]
    dataset = {"version": 1, "name": "基础参数提取评测集", "cases": selected}
    evaluation = {"model": "fake", "judge_model": None, "judge_prompt": None, "source_sha256": {"grader": "test"}}
    model = ScriptedModel(responses=[call("species_compose", compose_args("福建省" if wrong else "广东省"), f"call-{i}")
                                    for i in range(len(selected))])
    asyncio.run(run_selection(
        {"basic_extraction_cases": dataset}, catalog,
        {"layers": ["basic_extraction_cases"], "batches": batches, "case_id": None},
        evaluation=evaluation, output_dir=path, model=model, model_name="fake", version="offline",
        app_config=config, schemas=schemas,
    ))
    return path


def test_new_batch_is_partial_then_merge_is_complete(tmp_path, config, schemas):
    first = make_run(tmp_path / "first", [0], config, schemas)
    second = make_run(tmp_path / "second", [1], config, schemas)
    summary, records = read_run(second)
    assert len(records) == 1
    cumulative = summary["metrics"]["cumulative"]["1"]
    assert cumulative["total_cases"] == 1 and cumulative["expected_cases"] == 2
    assert cumulative["complete"] is False and cumulative["missing_case_ids"] == ["case-0"]
    before = {p: file_hash(p) for root in [first, second] for p in root.rglob("*.json")}
    output = tmp_path / "merged"
    metrics = merge_runs([first, second], output, {})
    assert metrics["overall"]["passed"] == 2
    assert metrics["cumulative"]["0"]["total_cases"] == 1
    assert metrics["cumulative"]["1"]["total_cases"] == 2
    assert metrics["cumulative"]["1"]["complete"] is True
    assert {p: file_hash(p) for p in before} == before
    sources = read_json(output / "sources.json")
    assert len(sources["cases"]) == 2
    for item in sources["cases"]:
        path = output / item["graded_results"]
        assert any(g["id"] == item["id"] for g in read_json(path)["results"])
    assert set(p.name for p in output.iterdir()) == {"sources.json", "metrics.json"}
    refresh_run(first)
    assert read_json(first / "summary.json")["metrics"]["overall"]["passed"] == 1


def test_conflicting_results_need_explicit_choice_even_when_one_passes(tmp_path, config, schemas):
    first = make_run(tmp_path / "pass", [0], config, schemas)
    second = make_run(tmp_path / "fail", [0], config, schemas, wrong=True)
    output = tmp_path / "merged"
    with pytest.raises(ValueError, match="重复题"):
        merge_runs([first, second], output, {})
    assert not output.exists()
    with pytest.raises(ValueError, match="不包含该题"):
        merge_runs([first, second], output, {"case-0": str(tmp_path / "absent")})
    metrics = merge_runs([first, second], output, {"case-0": str(second)})
    assert metrics["overall"]["failed"] == 1 and metrics["overall"]["passed"] == 0
    assert (output / read_json(output / "sources.json")["cases"][0]["run"]).resolve() == second.resolve()
    with pytest.raises(FileExistsError):
        merge_runs([first, second], output, {"case-0": str(first)})


@pytest.mark.parametrize("change", ["evaluation", "catalog"])
def test_inconsistent_runs_are_not_combined(tmp_path, config, schemas, change):
    first = make_run(tmp_path / "first", [0], config, schemas)
    second = make_run(tmp_path / "second", [1], config, schemas)
    summary = read_json(second / "summary.json")
    if change == "evaluation":
        summary["evaluation"]["source_sha256"]["grader"] = "changed"
        path = second / "basic_extraction_cases/results.json"
        raw = read_json(path)
        raw["evaluation"] = summary["evaluation"]
        write_json(path, raw)
    else:
        # 改动未在本次运行的旧题，也必须识别题库版本不一致。
        summary["catalog"][0]["case_sha256"] = "changed"
    write_json(second / "summary.json", summary)
    with pytest.raises(ValueError, match="不同|发生变化"):
        merge_runs([first, second], tmp_path / "merged", {})
    assert not (tmp_path / "merged").exists()


def test_changed_raw_input_is_rejected(tmp_path, config, schemas):
    run = make_run(tmp_path / "run", [0], config, schemas)
    path = run / "basic_extraction_cases/results.json"
    raw = read_json(path)
    raw["results"][0]["steps"][0]["input"] = "另一道题"
    write_json(path, raw)
    with pytest.raises(ValueError, match="原始步骤"):
        merge_runs([run], tmp_path / "merged", {})


def test_interrupted_run_keeps_evidence_and_cannot_be_merged(tmp_path, config, schemas, monkeypatch):
    from evals.slots import run as runner
    original = runner.run_dataset

    async def interrupt_after_save(*args, **kwargs):
        await original(*args, **kwargs)
        raise asyncio.CancelledError()

    monkeypatch.setattr(runner, "run_dataset", interrupt_after_save)
    path = tmp_path / "interrupted"
    with pytest.raises(asyncio.CancelledError):
        make_run(path, [0], config, schemas)
    assert read_json(path / "summary.json")["status"] == "interrupted"
    assert read_json(path / "basic_extraction_cases/results.json")["evaluation"]["model"] == "fake"
    with pytest.raises(ValueError, match="已完成"):
        read_run(path)


def test_model_metadata_records_settings_without_credentials(config):
    config.models = [ModelConfig(name="fake", api_key="MUST_NOT_SAVE_KEY", base_url="https://example.invalid")]
    metadata = evaluation_metadata(config, "fake", None, 120)
    encoded = json.dumps(metadata)
    assert "MUST_NOT_SAVE_KEY" not in encoded and "api_key" not in encoded
    assert metadata["model_configs"]["fake"]["base_url"] == "https://example.invalid"
    assert metadata["source_sha256"]
    config.summarization.enabled = not config.summarization.enabled
    assert evaluation_metadata(config, "fake", None, 120) != metadata


def test_cli_runs_one_selected_case_and_summary_commands(tmp_path, config, schemas, monkeypatch):
    import sys
    from evals.slots import run as runner
    from evals.slots import summarize as summary_cli

    class NamedModel(ScriptedModel):
        model_name: str = "fake"

    config.models = [ModelConfig(name="fake", api_key="unused")]
    case = read_json(DATASETS / "basic_extraction_cases.json")["cases"][0]
    expected = case["steps"][0]["expected"]
    model = NamedModel(responses=[call(expected["tool"], expected["args"])])
    monkeypatch.setattr(runner, "get_app_config", lambda: config)
    monkeypatch.setattr(runner, "create_chat_model", lambda *args, **kwargs: model)
    output = tmp_path / "cli-run"
    monkeypatch.setattr(sys, "argv", ["run.py", "--version", "offline", "--model", "fake",
                                      "--batches", "0", "--case-id", case["id"], "--output-dir", str(output)])
    assert runner.main() == 0
    summary, records = read_run(output)
    assert list(records) == [case["id"]]
    assert summary["metrics"]["overall"]["passed"] == 1
    assert summary["metrics"]["cumulative"]["0"]["expected_cases"] == 68
    monkeypatch.setattr(sys, "argv", ["summarize.py", "run", str(output)])
    assert summary_cli.main() == 0
    merged = tmp_path / "cli-summary"
    monkeypatch.setattr(sys, "argv", ["summarize.py", "merge", str(output), "--output-dir", str(merged)])
    assert summary_cli.main() == 0
    assert read_json(merged / "metrics.json")["overall"]["total_cases"] == 1


def test_cli_rejects_empty_selection_before_model_creation(tmp_path, monkeypatch):
    import sys
    from evals.slots import run as runner

    create_model = Mock(side_effect=AssertionError("不应创建模型"))
    monkeypatch.setattr(runner, "create_chat_model", create_model)
    monkeypatch.setattr(sys, "argv", ["run.py", "--version", "offline", "--batches", "99",
                                      "--output-dir", str(tmp_path / "unused")])
    with pytest.raises(SystemExit):
        runner.main()
    create_model.assert_not_called()
    assert not (tmp_path / "unused").exists()


def test_merge_new_catalog_batch_and_not_evaluable(tmp_path, config, schemas):
    first = make_run(tmp_path / "first", [0], config, schemas)
    second = make_run(tmp_path / "second", [1], config, schemas)
    # 第一次运行时只有初始题库；新增 ID 不应被误认为旧题发生变化。
    summary = read_json(first / "summary.json")
    summary["catalog"] = summary["catalog"][:1]
    write_json(first / "summary.json", summary)
    path = second / "basic_extraction_cases/graded_results.json"
    graded = read_json(path)
    grade = graded["results"][0]
    grade.update(verdict="not_evaluable", score=None)
    grade["steps"][0].update(verdict="not_evaluable", score=None, reasons=["判分异常"])
    write_json(path, graded)
    metrics = merge_runs([first, second], tmp_path / "merged", {})
    assert metrics["overall"]["total_cases"] == 2
    assert metrics["overall"]["not_evaluable"] == 1
    assert metrics["overall"]["evaluable_coverage_percent"] == 50
    assert metrics["cumulative"]["1"]["complete"] is True
