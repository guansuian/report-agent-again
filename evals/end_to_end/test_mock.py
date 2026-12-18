"""通过项目真实工具检查 Mock，不运行模型。小样本的期望值可直接手算。"""

import asyncio
import json
import sys
from pathlib import Path
from shutil import copyfile

import pytest

from core.clients import CompanyClientError, get_company_client
from core.runtime.request_context import use_company_access
from core.tools.tools import get_available_tools

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evals.end_to_end.mock.client import DATA_DIR, MockClient


TOOLS = {tool.name: tool for tool in get_available_tools()}
WEEK = {"start_time": "2026-12-11", "end_time": "2026-12-17"}
PRIOR = {"start_time": "2026-12-04", "end_time": "2026-12-10"}
MONTH = {"start_time": "2026-11-18", "end_time": "2026-12-17"}


def invoke(name, **args):
    message = TOOLS[name].invoke({"type": "tool_call", "id": "offline", "name": name, "args": args})
    return json.loads(message.content)


@pytest.fixture(scope="module")
def client():
    with MockClient() as mock:
        yield mock


@pytest.fixture(autouse=True)
def bind_client(client):
    with use_company_access(client, None):
        yield


@pytest.fixture
def sample(tmp_path):
    # 101 深圳公园，102 深圳学校，107 广州公园。前期为零与前期无记录分开测试。
    for table in ("devices", "regions", "mosquitoes", "habitats"):
        copyfile(DATA_DIR / f"{table}.csv", tmp_path / f"{table}.csv")
    (tmp_path / "records.csv").write_text(
        "record_id,observed_at,device_id,mosquito_code,sex,monitor_count,temp,hum\n"
        "1,2026-12-10T23:59:59+08:00,101,S01,2,0,15,35\n"
        "2,2026-12-11T00:00:00+08:00,101,S01,2,12,15,35\n"
        "3,2026-12-11T12:00:00+08:00,101,S01,1,5,15.5,35.5\n"
        "4,2026-12-11T13:00:00+08:00,102,S01,2,8,16,65\n"
        "5,2026-12-11T14:00:00+08:00,107,S01,2,30,25,80\n"
        "6,2026-12-12T00:00:00+08:00,101,S03,1,20,30,\n"
        "7,2026-12-12T01:00:00+08:00,102,S01,2,0,31,90\n",
        encoding="utf-8",
    )
    with MockClient(tmp_path) as mock, use_company_access(mock, None):
        yield mock


def test_device_and_dictionary_lookup():
    # 3.6-01 / 02 / 09、4-07
    overview = invoke("device_overview")
    assert overview["summary"]["total_devices"] == 30
    assert overview["by_device_type"]["mosquito"]["total_devices"] == 24
    assert overview["by_device_type"]["catch"]["total_devices"] == 6
    device, = invoke("device_list", keyword="星尘X2-0543")["devices"]
    assert device["id"] == 101 and device["type"] == "mosquito" and device["status"] == 1
    assert device["district"] == "南山区" and device["monitor_address"]
    assert invoke("device_list", keyword=device["code"])["devices"] == [device]
    assert invoke("device_list", city="深圳市", page_size=2, page=2)["total"] == 7
    assert invoke("dictionaries", keyword="公园")["items"][0]["code"] == "park"
    genus, = invoke("mosquito_dictionaries", keyword="伊蚊属")["items"]
    children = invoke("mosquito_dictionaries", parent_code=genus["code"])["items"]
    assert genus["has_children"] and {row["code"] for row in children} == {"S01", "S02"}
    assert children[0]["query_value"] == "Aedes albopictus"


def test_small_sample_filters_and_midnight(sample):
    assert invoke("species_compose", **WEEK, city="深圳市")["total_count"] == 45
    result = invoke("species_compose", **WEEK, city="深圳市", species="白纹伊蚊", sex="female")
    assert result["total_count"] == 12 + 8
    result = invoke("region_analysis", **WEEK, region_level="city", mosquito_codes=["S01"],
                    sexes=[2], environment_filters=[{"sensor_type": "temp", "upper": 25}])
    assert result["scope_monitor_count"] == 20
    result = invoke("region_analysis", start_time="2026-12-11", end_time="2026-12-11", region_level="city")
    assert result["scope_monitor_count"] == 55
    assert invoke("species_compose", start_time="2026-12-11", end_time="2026-12-11")["total_count"] == 55
    query = dict(result["query"], filters={"region_codes": ["440000", "440300"]})
    data = sample.post("/api/v1/statistics/region-analysis", json=query)["data"]
    assert data["scope_monitor_count"] == 55


def test_different_ratio_denominators(sample):
    area = invoke("region_analysis", **WEEK, region_level="city", top_n=1)
    assert area["total"] == 1 and area["scope_monitor_count"] == 75
    first, = area["regions"]
    assert first["valid_device_count"] == 2 and first["avg_monitor_count"] == 22.5
    assert first["ratio"] == 60
    ranked = invoke("device_rank", **WEEK, top_n=1)["data"]
    assert ranked[0]["device_id"] == 101 and ranked[0]["ratio"] == 100
    grouped = invoke("habitat_analysis", **WEEK, group_by="habitat_species", top_n=1)["rows"]
    assert grouped[0]["ratio"] == pytest.approx(47 / 67 * 100)
    assert grouped[0]["valid_device_count"] == 2
    daily = invoke("habitat_analysis", **WEEK, group_by="time_habitat", time_unit="day")["rows"]
    assert daily[0]["bucket_start"] == "2026-12-11T00:00:00+08:00"
    assert daily[0]["ratio"] == pytest.approx(47 / 55 * 100)


def test_zero_and_missing_records_are_distinct(sample):
    result = invoke("region_analysis", **PRIOR, region_level="city", include_zero=True, sort_by="avg_monitor_count")
    first, second = result["regions"][:2]
    assert first["valid_device_count"] == 1 and first["avg_monitor_count"] == 0
    assert second["data_status"] == "no_records" and second["avg_monitor_count"] is None
    assert first["ratio"] is None and second["ratio"] is None
    periods = dict(current_period=WEEK, previous_period=PRIOR)
    zero = invoke("period_compare", **periods)
    assert zero["difference"] == 75 and zero["growth_rate"] is None
    assert zero["growth_reason"] == "PREVIOUS_PERIOD_ZERO"
    missing = invoke("period_compare", **periods, city="广州市")
    assert missing["difference"] is None and missing["growth_reason"] == "NO_RECORDS"


def default_axes():
    description = TOOLS["environment_distribution"].description
    example, _ = json.JSONDecoder().raw_decode(description[description.index('{"axes"'):])
    return example["axes"]


def test_environment_boundaries_and_missing_values(sample):
    axes = default_axes()
    result = invoke("environment_distribution", **WEEK, axes=axes)
    groups = {tuple(row["interval_ids"]): row["monitor_count"] for row in result["groups"]}
    assert groups == {("t1", "h0"): 12, ("t2", "h1"): 5, ("t2", "h2"): 8,
                      ("t2", "h3"): 30, ("t4", "h4"): 0}
    assert result["quality"]["excluded_record_count"] == 1
    assert result["matched_monitor_count"] == 55
    custom = {"sensor_type": "temp", "intervals": [{"id": "first", "lower": 0, "upper": 15}]}
    assert invoke("environment_distribution", **WEEK, axes=[custom])["groups"] == []
    custom["intervals"][0]["upper_inclusive"] = True
    assert invoke("environment_distribution", **WEEK, axes=[custom])["matched_monitor_count"] == 12


def test_batch_totals_and_trends():
    # 3.1、4-01、3.3、3.7-02、4-07、3.8-01/03。数值只用于检查第 0 批固定数据。
    assert invoke("species_compose", **WEEK, city="深圳市", species="白纹伊蚊", sex="female")["total_count"] == 1089
    for province, count in [("广东省", 8028), ("福建省", 3534)]:
        assert invoke("species_compose", **WEEK, province=province)["total_count"] == count
    week = invoke("species_trend", **WEEK)
    assert [row["total_count"] for row in week["data"]] == [2404, 2067, 2347, 2015, 2365, 2336, 1358]
    compare = invoke("period_compare", current_period=WEEK, previous_period=PRIOR)
    assert compare["difference"] == 14892 - 15368
    assert compare["growth_rate"] == pytest.approx(-476 / 15368 * 100)
    species = invoke("species_compose", **WEEK)["data"]
    assert species[0]["species_name"] == "白纹伊蚊" and species[0]["ratio"] == pytest.approx(3752 / 14892 * 100)
    for city, devices, count in [("深圳市", 7, 5219), ("广州市", 5, 2809)]:
        assert invoke("device_overview", city=city)["summary"]["total_devices"] == devices
        result = invoke("species_compose", **WEEK, city=city)
        assert len(result["data"]) == 7 and result["total_count"] == count
        assert sum(row["ratio"] for row in result["data"]) == pytest.approx(100)
        assert invoke("species_trend", **WEEK, city=city)["total_count"] == count
    assert invoke("species_trend", **WEEK, dev_ids=[101])["total_count"] == 932
    assert invoke("species_compose", **WEEK, dev_ids=[101])["total_count"] == 932


def test_batch_rankings_and_city_breakdown():
    # 3.2、4-05、3.7-05、3.8-02
    provinces = invoke("region_analysis", **WEEK, region_level="province", page_size=1, page=2)
    assert provinces["regions"][0]["rank"] == 2 and provinces["regions"][0]["region_name"] == "福建省"
    assert provinces["scope_monitor_count"] == 14892
    for level, filters, top in [("province", {}, "广东省"), ("city", {"province": "广东省"}, "深圳市"),
                                ("district", {"city": "深圳市"}, "南山区")]:
        result = invoke("region_analysis", **WEEK, region_level=level, **filters)
        assert result["regions"][0]["region_name"] == top
    ranked = invoke("device_rank", **MONTH, province="广东省", species=["白纹伊蚊"], top_n=5)
    assert [row["device_id"] for row in ranked["data"]] == [101, 107, 102, 105, 104]
    first = invoke("device_rank", **WEEK, city="深圳市", species=["白纹伊蚊"], top_n=1)
    assert first["data"][0]["total_count"] == 382
    cities = invoke("region_analysis", **MONTH, province="广东省", region_level="city", mosquito_codes=["S01"])
    assert [row["monitor_count"] for row in cities["regions"]] == [6468, 3256]
    trend = invoke("species_trend", **MONTH, province="广东省", species="白纹伊蚊")
    assert trend["total_count"] == 9724 and len(trend["data"]) == 30


def test_batch_habitat_and_environment():
    # 3.4、3.5
    rows = invoke("habitat_analysis", **WEEK, habitat_codes=["park", "hospital"])["rows"]
    assert [row["monitor_count"] for row in rows] == [3712, 2831]
    park = invoke("habitat_analysis", **WEEK, province="广东省", habitat_codes=["park"], mosquito_codes=["S01"])
    assert park["rows"][0]["monitor_count"] == 591
    axes = default_axes()
    temps = invoke("environment_distribution", **WEEK, axes=axes[:1])
    assert temps["groups"][0]["interval_ids"] == ["t3"]
    joint = invoke("environment_distribution", **MONTH, city="深圳市", mosquito_codes=["S01"], axes=axes)
    assert len(joint["groups"]) == 30
    assert joint["groups"][0]["interval_ids"] == ["t3", "h4"]
    assert joint["groups"][0]["monitor_count"] == 896
    intervals = [{"id": str(lo), "lower": lo, "upper": hi} for lo, hi in [(0, 15), (16, 25), (26, 30)]]
    custom = invoke("environment_distribution", **WEEK, axes=[{"sensor_type": "temp", "intervals": intervals}])
    assert {g["interval_ids"][0]: g["monitor_count"] for g in custom["groups"]} == {"0": 567, "16": 2309, "26": 3564}


def test_parallel_requests_and_context_restoration(client):
    async def query():
        calls = [TOOLS["species_compose"].ainvoke(dict(WEEK, city=city)) for city in ["深圳市", "广州市"] * 4]
        return await asyncio.gather(*calls)

    answers = asyncio.run(query())
    assert [json.loads(item)["total_count"] for item in answers] == [5219, 2809] * 4
    with use_company_access(None, None):
        with pytest.raises(RuntimeError):
            get_company_client()
    assert get_company_client() is client


def test_unsupported_request_never_uses_http(client):
    with pytest.raises(CompanyClientError):
        client.get("/api/v1/unimplemented")
    with pytest.raises(CompanyClientError):
        client.post("/api/v1/statistics/environment/correlation", json={})
    with pytest.raises(CompanyClientError):
        client.get("/api/v1/device/list", params={"tenant_id": 1})
