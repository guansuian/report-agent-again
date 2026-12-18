"""用原始 CSV 和手算样例交叉核对标准答案，不经过 Agent 或真实接口。"""

import csv
import json
import sys
from collections import Counter
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from shutil import copyfile
from statistics import linear_regression

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.end_to_end.generate_answers import (
    DATA_DIR, METHODS, TODAY, BusinessMethods, calculate, generate, load_cases, top_names, trend,
)
from evals.end_to_end.mock.client import MockClient


@pytest.fixture(scope="module")
def cases():
    result = generate()
    assert result["as_of"] == "2026-12-17T15:00:00+08:00"
    assert len(result["csv_sha256"]) == 5
    return {case["id"]: case for case in result["cases"]}


def test_questions_and_date_replies(cases):
    assert len(cases) == 24
    assert Counter(c["mode"] for c in cases.values()) == {"单轮": 17, "多轮": 7}
    groups = Counter(c["category"] for c in cases.values())
    assert len(groups) == 8 and set(groups.values()) == {3}
    assert all(c["batch"] == 0 and c["required"] and c["scoring_criteria"] for c in cases.values())
    replies = {k for k, c in cases.items() if c["dialogue"][0]["expected_action"] == "clarify_parameters"}
    assert replies == {"3.3-10", "3.4-07", "3.5-01", "3.5-07"}
    for key in replies:
        first, second = cases[key]["dialogue"][:2]
        assert first["required_parameters"] == ["date"]
        assert second["user"] == "最近7天" and first["question_number"] == second["question_number"]
        assert "dates" not in second
        assert "最近7天" not in first["user"]
    messages = {k: [step["user"] for step in c["dialogue"]] for k, c in cases.items()}
    assert messages["4-05"] == ["广东哪个城市最多？", "最近7天的蚊虫监测总量。", "深圳哪个区最多？"]
    assert cases["4-05"]["dialogue"][0]["expected_action"] == "clarify_intent"
    assert [step["params"]["days"] for step in load_cases()["4-05"]["reference"]] == [7, 7]
    assert messages["4-01"] == ["广东最近7天多少只蚊虫？", "那福建呢？"]
    assert messages["4-07"] == ["查一下星尘X2-0543。", "它最近7天监测了多少只？"]
    assert cases["4-07"]["dialogue"][0]["expected_action"] == "clarify_intent"
    assert cases["3.8-01"]["dialogue"][0]["expected_action"] == "answer"


def read_table(name):
    with (DATA_DIR / f"{name}.csv").open(encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture(scope="module")
def records():
    # 直接读 CSV，独立于 MockClient 的关联和筛选代码。
    devices = {row["id"]: row for row in read_table("devices")}
    rows = []
    for row in read_table("records"):
        device = devices[row["device_id"]]
        row["region"] = device["region_code"]
        row["habitat"] = device["habitat_code"]
        row["device"] = device["name"]
        row["day"] = row["observed_at"][:10]
        row["count"] = int(row["monitor_count"])
        rows.append(row)
    return rows


def grouped(rows, key):
    totals = Counter()
    for row in rows:
        totals[row[key]] += row["count"]
    return totals


def test_counts_ranks_and_devices(cases, records):
    expected = {k: c["required"] for k, c in cases.items()}
    week = [r for r in records if r["day"] >= "2026-12-11"]
    sz = [r for r in week if r["region"].startswith("4403")]
    females = [r for r in sz if r["mosquito_code"] == "S01" and r["sex"] == "2"]
    assert expected["3.1-05"]["监测只数"] == sum(r["count"] for r in sz) == 5219
    assert expected["3.1-10"]["监测只数"] == sum(r["count"] for r in females) == 1089
    assert expected["4-01"] == {"第一轮广东省只数": 8028, "第二轮福建省只数": 3534}
    assert expected["3.2-01"] == {"省份": "广东省"}
    assert expected["4-05"] == {"第一轮城市": "深圳市", "第二轮区县": "南山区"}
    gd = [r for r in records if r["day"] >= "2026-11-18" and r["region"].startswith("44")
          and r["mosquito_code"] == "S01"]
    ranked = grouped(gd, "device").most_common()
    assert ranked[4][1] > ranked[5][1]
    assert expected["3.2-10"]["设备名单"] == [name for name, count in ranked[:5]]
    assert expected["3.3-01"]["逐日只数"] == grouped(week, "day")
    prior = sum(r["count"] for r in records if "2026-12-04" <= r["day"] < "2026-12-11")
    total = sum(r["count"] for r in week)
    assert expected["3.3-08"] == {"变化只数": total - prior} == {"变化只数": -476}
    assert expected["3.3-10"]["白纹伊蚊占比%"] == grouped(week, "mosquito_code")["S01"] * 100 / total
    assert expected["3.4-02"]["公园只数"] == grouped(week, "habitat")["park"]
    assert expected["3.4-07"] == {"较多生境": "公园"}
    assert expected["3.4-09"]["监测只数"] == sum(r["count"] for r in gd if r["day"] >= "2026-12-11"
                                                and r["habitat"] == "park")
    devices = read_table("devices")
    assert expected["3.6-01"]["当前设备台数"] == len(devices)
    assert expected["3.6-02"] == {"监测设备台数": 24, "捕蚊设备台数": 6}
    assert expected["3.6-09"] == {"部署地点": "深圳市南山区模拟公园101号点"}
    assert expected["3.7-05"] == {"设备": "星尘X2-0543"}
    assert cases["4-07"]["evidence"]["第一轮设备信息"] == {"名称": "星尘X2-0543", "类型": "监测设备",
                                       "部署地点": devices[0]["monitor_address"], "当前状态": "在线"}
    assert expected["4-07"]["第二轮监测只数"] == grouped(week, "device")["星尘X2-0543"] == 932
    assert expected["3.8-02"]["总只数"] == sum(r["count"] for r in gd)
    assert expected["3.8-02"]["各市只数"] == {"深圳市": 6468, "广州市": 3256}


def test_composition(cases, records):
    names = {r["code"]: r["name"] for r in read_table("mosquitoes")}
    analysis = cases["3.8-01"]["required"]
    for city, code, devices in [("深圳市", "4403", 7), ("广州市", "4401", 5)]:
        rows = [r for r in records if r["day"] >= "2026-12-11" and r["region"].startswith(code)]
        counts = grouped(rows, "mosquito_code")
        total = sum(counts.values())
        shares = {names[k]: v * 100 / total for k, v in counts.most_common()}
        assert cases["3.8-03"]["required"][city] == {
            "总只数": total, "各蚊种占比%": shares, "当前设备台数": devices,
        }
        if city == "深圳市":
            assert analysis["总只数"] == total
            assert list(analysis["按数量降序的各蚊种占比%"].items()) == list(shares.items())
            assert analysis["最高占比蚊种"] == next(iter(shares))


def test_environment_from_raw_observations(cases, records):
    # 对照计算先取整，不复用 Mock 的半单位边界。
    def band(value, upper_bounds):
        rounded = Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return next(upper for upper in upper_bounds if rounded <= upper)

    temps, joint, custom = Counter(), Counter(), Counter()
    for row in records:
        temp = band(row["temp"], [15, 25, 30, 35, 80])
        if row["day"] >= "2026-12-11":
            temps[temp] += row["count"]
            for low, high in [(0, 15), (16, 25), (26, 30)]:
                if low <= Decimal(row["temp"]) < high:
                    custom[f"[{low}, {high})℃"] += row["count"]
        if row["day"] >= "2026-11-18" and row["region"].startswith("4403") and row["mosquito_code"] == "S01":
            hum = band(row["hum"], [35, 50, 65, 80, 90, 100])
            joint[temp, hum] += row["count"]
    assert temps.most_common(1)[0][0] == 30
    assert cases["3.5-01"]["required"] == {"温度区间": "26–30℃"}
    assert cases["3.5-07"]["required"]["各区间只数"] == custom
    assert joint.most_common(1) == [((30, 90), 896)]
    assert cases["3.5-09"]["required"] == {"温湿度组合": "26–30℃、81–90%"}
    assert cases["3.5-09"]["evidence"]["该组合只数"] == 896


@pytest.mark.parametrize("key,direction,n", [
    ("3.7-02", "总体下降", 6), ("3.8-01", "总体上升", 6), ("3.8-02", "基本持平", 29),
])
def test_trends(cases, key, direction, n):
    evidence = cases[key]["evidence"]
    counts = [v for day, v in sorted(evidence["逐日只数"].items()) if day < "2026-12-17"]
    assert len(counts) == n
    slope, _ = linear_regression(range(n), counts)
    change = slope * (n - 1) / (sum(counts) / n) * 100
    assert evidence["拟合"]["变化幅度%"] == pytest.approx(change)
    assert cases[key]["required"]["总体趋势"] == direction


@pytest.mark.parametrize("counts,direction,percent", [
    ([39, 41], "基本持平", 5), ([41, 39], "基本持平", -5),
    ([38, 42], "总体上升", 10), ([42, 38], "总体下降", -10),
    ([0, 0], "基本持平", None), ([0, 10], "总体上升", 200),
    ([10], "数据不足", None), ([1, None, 3], "数据不足", None),
])
def test_trend_boundaries(counts, direction, percent):
    start = TODAY - timedelta(days=len(counts))
    daily = {TODAY.isoformat(): 99999}
    for i, count in enumerate(counts):
        if count is not None:
            daily[(start + timedelta(days=i)).isoformat()] = count
    fit = trend(daily, start)
    assert fit["方向"] == direction and fit["变化幅度%"] == percent


def test_ambiguous_ranks():
    with pytest.raises(ValueError, match="并列"):
        top_names({"甲": 2, "乙": 2})
    with pytest.raises(ValueError, match="并列"):
        top_names(dict(zip("甲乙丙丁戊己", [10, 9, 8, 7, 6, 6])), 5)


def test_new_snapshot_changes_totals_but_not_complete_days(tmp_path, cases):
    for path in DATA_DIR.glob("*.csv"):
        copyfile(path, tmp_path / path.name)
    with (tmp_path / "records.csv").open("a", encoding="utf-8") as stream:
        stream.write("99999,2026-12-17T15:00:00+08:00,101,S01,2,1,15,65\n")
    changed = {c["id"]: c for c in generate(tmp_path)["cases"]}
    assert changed["3.1-10"]["required"]["监测只数"] == 1090
    assert changed["3.3-08"]["required"]["变化只数"] == -475
    assert changed["3.7-02"]["evidence"]["拟合"] == cases["3.7-02"]["evidence"]["拟合"]
    with (tmp_path / "records.csv").open("a", encoding="utf-8") as stream:
        stream.write("100000,2026-12-17T15:00:01+08:00,101,S01,2,1,15,65\n")
    with pytest.raises(ValueError, match="晚于评测时刻"):
        generate(tmp_path)


def test_reference_plan_is_private(cases):
    plans = load_cases()
    assert set(cases) == set(plans)
    assert all("reference" not in c for c in cases.values())
    assert sum(len(c["reference"]) for c in plans.values()) == 31
    assert {s["method"] for c in plans.values() for s in c["reference"]} == set(METHODS)


def test_new_case_uses_its_params_not_the_id(tmp_path, monkeypatch):
    import evals.end_to_end.generate_answers as generator

    folder = tmp_path / "datasets"
    folder.mkdir()
    case = {
        "id": "new", "batch": 1, "scenario": "单省",
        "dialogue": [{"user": "福建省最近7天监测了多少只？", "question_number": 1, "expected_action": "answer"}], "scoring_criteria": "给出福建省总量",
        "reference": [{"step": 1, "question_number": 1, "method": "total",
                       "params": {"province": "福建省", "days": 7}}],
    }
    dataset = {"version": 3, "name": "数据基础查询", "cases": [case]}
    (folder / "new.json").write_text(json.dumps(dataset), encoding="utf-8")
    monkeypatch.setattr(generator, "HERE", tmp_path)
    item, = generate()["cases"]
    assert item["batch"] == 1
    assert item["required"] == {"监测只数": 3534}


def ranking_followup():
    return {
        "id": "排名示例",
        "dialogue": [
            {"question_number": 1, "user": "哪5个省份最多？", "expected_action": "clarify_parameters",
             "required_parameters": ["date"]},
            {"question_number": 1, "user": "最近7天", "expected_action": "answer"},
            {"question_number": 2, "user": "第一名有多少台设备？", "expected_action": "answer"},
        ],
        "reference": [
            {"step": 1, "question_number": 1, "method": "region_rank",
             "params": {"region_level": "province", "days": 7, "top_n": 5}},
            {"step": 2, "question_number": 2, "method": "device_count",
             "params": {"province": {"from_step": 1, "field": "first_region"}}},
        ],
    }


def test_dynamic_first_region_and_fixed_city(tmp_path):
    # 只在测试副本中补足五省，正式题库和三省基线保持不变。
    for path in DATA_DIR.glob("*.csv"):
        copyfile(path, tmp_path / path.name)
    for code, name, count in [(32, "江苏省", 12), (43, "湖南省", 8)]:
        with (tmp_path / "regions.csv").open("a", encoding="utf-8") as stream:
            stream.write(f"{code}0000,{name},province,\n{code}0100,样例市{code},city,{code}0000\n")
            stream.write(f"{code}0101,样例区{code},district,{code}0100\n")
        with (tmp_path / "devices.csv").open("a", encoding="utf-8") as stream:
            stream.write(f"{code},TEST-{code},样例{code},mosquito,{code}0101,park,地址,1,True\n")
        with (tmp_path / "records.csv").open("a", encoding="utf-8") as stream:
            stream.write(f"900{code},2026-12-17T14:00:00+08:00,{code},S01,2,{count},15,65\n")
    case = ranking_followup()
    with MockClient(tmp_path) as client:
        methods = BusinessMethods(client)
        first = calculate(methods, case)["required"]
        assert first["第一轮省份名单"] == ["广东省", "福建省", "浙江省", "江苏省", "湖南省"]
        assert first["第二轮当前设备台数"] == 12

        # 只改内存中的数量，重用同一份题目，验证第一名与第二问的设备数一起变化。
        client.db.execute("UPDATE observations SET monitor_count = monitor_count * 3 WHERE province = '福建省'")
        changed = calculate(methods, case)["required"]
        assert changed["第一轮省份名单"][0] == "福建省"
        assert changed["第二轮当前设备台数"] == 9

        client.db.execute("UPDATE observations SET monitor_count = monitor_count * 2 WHERE city = '广州市'")
        fixed = calculate(methods, load_cases()["4-05"])
        assert fixed["required"] == {"第一轮城市": "广州市", "第二轮区县": "南山区"}

        # 即便前五名名单可以确定，并列第一时也不能擅自选其中一省。
        client.db.execute("UPDATE observations SET monitor_count = 20000 WHERE province IN ('湖南省', '江苏省')")
        with pytest.raises(ValueError, match="没有可唯一确定的字段 first_region"):
            calculate(methods, case)


def test_invalid_reference_plans():
    with MockClient() as client:
        methods = BusinessMethods(client)
        with pytest.raises(ValueError, match="数据不足"):
            calculate(methods, ranking_followup())
        for change, reason in [
            ({"step": 2}, "step"), ({"question_number": 2}, "question_number"),
            ({"method": "_get"}, "未知计算方法"), ({"method": "environment_correlation"}, "未知计算方法"),
            ({"params": {"top_n": 0}}, "正整数"), ({"params": {"days": 30}}, "最近7天"),
            ({"params": {"province": {"from_step": 1, "field": "first_region"}}}, "已完成"),
            ({"params": {"province": {"from_step": 2, "field": "first_region"}}}, "已完成"),
        ]:
            case = ranking_followup()
            case["reference"][0].update(change)
            with pytest.raises(ValueError, match=reason):
                calculate(methods, case)
        case = load_cases()["4-07"]
        case["reference"][1]["params"]["device_id"]["field"] = "missing"
        with pytest.raises(ValueError, match="4-07 步骤 2.*missing"):
            calculate(methods, case)
        case["reference"].pop()
        with pytest.raises(ValueError, match="未配置"):
            calculate(methods, case)


def test_combined_report_does_not_mix_query_ranges():
    case = load_cases()["3.8-01"]
    case["reference"][2]["params"]["city"] = "广州市"
    with MockClient() as client, pytest.raises(ValueError, match="合计与总只数不符"):
        calculate(BusinessMethods(client), case)


@pytest.mark.parametrize("change", [
    {"expected_action": "ask"}, {"question_number": 2}, {"user": " "},
    {"required_parameters": ["species"]},
])
def test_invalid_dialogue(change):
    from evals.end_to_end.generate_answers import validate_dialogue

    case = ranking_followup()
    case["dialogue"][0].update(change)
    with pytest.raises(ValueError):
        validate_dialogue(case)
