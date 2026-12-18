"""按题库 reference 中的计算步骤生成标准答案。运行 python evals/end_to_end/generate_answers.py。"""

import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import timedelta
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from evals.common import save_json
from evals.end_to_end.mock.client import DATA_DIR, VERSION, MockClient
from evals.end_to_end.mock.generate_data import AS_OF

OUTPUT = ROOT / "artifacts/evals/end_to_end/reference_answers.json"
TODAY = AS_OF.date()
TEMPERATURE = [(0, 15), (16, 25), (26, 30), (31, 35), (36, 80)]
HUMIDITY = [(0, 35), (36, 50), (51, 65), (66, 80), (81, 90), (91, 100)]


def load_cases():
    cases = {}
    for path in sorted((HERE / "datasets").glob("*.json")):
        dataset = json.loads(path.read_text(encoding="utf-8"))
        if dataset["version"] != 3:
            raise ValueError(f"{path.name} 需要第 3 版题库")
        for case in dataset["cases"]:
            key = case["id"]
            if key in cases:
                raise ValueError(f"重复题号 {key}")
            multiple = len(case["dialogue"]) > 1
            mode = "多轮" if multiple else "单轮"
            cases[key] = dict(case, category=dataset["name"], mode=mode)
    return cases


def trend(daily, start):
    """保留当天明细，只对原范围内完整的自然日做带截距线性回归。"""
    n = (TODAY - start).days
    days = [(start + timedelta(days=i)).isoformat() for i in range(n)]
    if n < 2 or any(day not in daily for day in days):
        return {"方向": "数据不足", "变化幅度%": None}

    counts = [daily[day] for day in days]
    mean = Fraction(sum(counts), n)
    # x 减去日序号均值后，斜率 = sum((x - x均值) * y) / sum((x - x均值)²)。
    center = Fraction(n - 1, 2)
    offsets = [i - center for i in range(n)]
    numerator = sum(x * y for x, y in zip(offsets, counts))
    denominator = sum(x * x for x in offsets)
    slope = numerator / denominator
    direction = "基本持平"
    change = None
    if mean:
        change = slope * (n - 1) * 100 / mean
        if change > 5:
            direction = "总体上升"
        elif change < -5:
            direction = "总体下降"
    return {
        "方向": direction, "拟合首日": days[0], "拟合末日": days[-1],
        "日均只数": float(mean), "日斜率": float(slope),
        "变化幅度%": float(change) if change is not None else None,
    }


def top_names(counts, n=1):
    names = sorted(counts, key=counts.get, reverse=True)
    if len(names) < n:
        raise ValueError(f"数据不足以确定前 {n} 名：{counts}")
    if len(names) > n and counts[names[n - 1]] == counts[names[n]]:
        raise ValueError(f"第 {n} 名存在影响答案的并列：{counts}")
    return names[:n]


def axis(sensor, bands, *, custom=False):
    """默认档按取整值含两端。自定义档按原值含下限、不含上限。"""
    intervals = []
    unit = "℃" if sensor == "temp" else "%"
    for low, high in bands:
        if custom:
            interval = {"id": f"[{low}, {high}){unit}", "lower": low, "upper": high}
        else:
            interval = {"id": f"{low}–{high}{unit}", "lower": low - 0.5, "upper": high + 0.5,
                        "lower_inclusive": low != 0}
        intervals.append(interval)
    return {"sensor_type": sensor, "intervals": intervals}


@dataclass
class Result:
    """必答项和复核依据会写入答案。fields 只供本题后续步骤引用。"""
    required: dict
    evidence: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)


def start_date(days, end=TODAY):
    return end - timedelta(days=days - 1)


def region_params(*, province=None, city=None, district=None):
    params = {}
    for key, name in (("province", province), ("city", city), ("district", district)):
        if name is not None:
            params[key] = name
    return params


class BusinessMethods:
    """接收业务条件，负责接口参数和计算。不读取题号、对话或被测 Agent 的输出。"""

    def __init__(self, client):
        self.client = client
        self.mosquitoes = self._dictionary("mosquito")
        self.habitats = self._dictionary("habitat")
        self.names = {m["query_value"]: m["name"] for m in self.mosquitoes.values() if m["level"] == "species"}
        self.region_codes = {}
        nodes = self._get("agent/regions")["list"]
        while nodes:
            node = nodes.pop()
            key = (node["level"], node["name"])
            self.region_codes[key] = node["code"]
            nodes.extend(node["children"])

    def _get(self, path, **params):
        response = self.client.get("/api/v1/" + path, params=params)
        return response["data"]

    def _post(self, path, days, **params):
        # POST 的结束时刻不计入。快照实际只到 AS_OF。
        query = {
            "contract_version": VERSION,
            "start_time": f"{start_date(days)}T00:00:00+08:00",
            "end_time": f"{TODAY + timedelta(days=1)}T00:00:00+08:00",
            **params,
        }
        response = self.client.post("/api/v1/statistics/" + path, json=query)
        return response["data"]

    def _dictionary(self, kind):
        data = self._get("agent/dictionaries", contract_version=VERSION, kind=kind, page_size=100)
        if len(data["items"]) != data["total"]:
            raise ValueError(f"{kind} 字典分页不完整")
        return {item["name"]: item for item in data["items"]}

    def _filters(self, *, species=None, **location):
        filters = {}
        region = region_params(**location)
        if len(region) > 1:
            raise ValueError("地区编码取并集，请只指定一个查询范围")
        if region:
            key, = region.items()
            filters["region_codes"] = [self.region_codes[key]]
        if species:
            filters["mosquito_codes"] = [self.mosquitoes[species]["code"]]
        return filters

    def _device(self, device):
        data = self._get("device/list", code=device)
        if data["total"] != 1:
            raise ValueError(f"{device} 必须唯一匹配")
        return data["list"][0]

    def _species(self, days, *, species=None, sex=None, device=None, device_id=None,
                 daily=False, end=TODAY, **location):
        start = start_date(days, end)
        params = region_params(**location)
        if species:
            params["monitor_type"] = self.mosquitoes[species]["query_value"]
        if sex:
            params["sex"] = {"female": 2, "male": 1}[sex]
        if device is not None:
            if device_id is not None:
                raise ValueError("不能同时指定设备名称和内部 ID")
            device_id = self._device(device)["id"]
        if device_id is not None:
            if type(device_id) is not int:
                raise ValueError("device_id 必须是设备内部 ID")
            params["dev_ids"] = str(device_id)
        if daily:
            params["time_unit"] = "day"
        data = self._get("statistics/species-compose", start_time=f"{start} 00:00:00",
                         end_time=f"{end} 23:59:59", **params)
        if not data.get("species") and not data.get("trend_points"):
            raise ValueError(f"查询无记录，不能当作零只：{start} 至 {end}，{params}")
        return data

    def _count(self, days, **params):
        rows = self._species(days, **params)["species"]
        return sum(row["count"] for row in rows)

    def total(self, days, **params):
        return Result({"监测只数": self._count(days, **params)})

    def _daily(self, days, **params):
        points = self._species(days, daily=True, **params)["trend_points"]
        counts = {point["time_point"]: point["total_count"] for point in points}
        if sum(counts.values()) != self._count(days, **params):
            raise ValueError("逐日合计与蚊种合计不一致")
        return counts

    def daily_counts(self, days, **params):
        counts = self._daily(days, **params)
        if len(counts) != days:
            raise ValueError("缺少日期，不能补零")
        return Result({"逐日只数": counts}, {"总只数": sum(counts.values())})

    def trend(self, days, **params):
        counts = self._daily(days, **params)
        fit = trend(counts, start_date(days))
        return Result({"总体趋势": fit["方向"]}, {"逐日只数": counts, "拟合": fit})

    def period_change(self, days, **params):
        current = self._count(days, **params)
        prior = self._count(days, end=TODAY - timedelta(days=days), **params)
        difference = current - prior
        rate = difference * 100 / prior if prior else None
        return Result({"变化只数": difference}, {"本期": current, "前期": prior, "变化率百分数": rate})

    def species_share(self, days, species, **params):
        total = self._count(days, **params)
        count = self._count(days, species=species, **params)
        return Result({species + "占比%": count * 100 / total}, {species + "只数": count, "全部只数": total})

    def _composition(self, days, **params):
        rows = self._species(days, **params)["species"]
        counts = {self.names[row["monitor_type"]]: row["count"] for row in rows}
        total = sum(counts.values())
        ordered = sorted(counts, key=counts.get, reverse=True)
        shares = {name: counts[name] * 100 / total for name in ordered}
        return counts, shares

    def species_composition(self, days, **params):
        counts, shares = self._composition(days, **params)
        return Result({"按数量降序的各蚊种占比%": shares, "最高占比蚊种": top_names(counts)[0]},
                      {"各蚊种只数": counts})

    def _regions(self, days, region_level, **params):
        filters = self._filters(**params)
        data = self._post("region-analysis", days, region_level=region_level, filters=filters, page_size=100)
        if len(data["regions"]) != data["total"]:
            raise ValueError("地区分页不完整")
        return {row["region_name"]: row["monitor_count"] for row in data["regions"]}

    def region_rank(self, days, region_level, top_n, **params):
        counts = self._regions(days, region_level, **params)
        ranking = top_names(counts, top_n)
        level, unit = {"province": ("省份", "省"), "city": ("城市", "市"), "district": ("区县", "区")}[region_level]
        parent = params.get("province") or params.get("city") or ""
        area = parent.removesuffix("省").removesuffix("市")
        evidence = {f"{area}各{unit}只数": counts}
        required = {level: ranking[0]} if top_n == 1 else {level + "名单": ranking}
        # 前 N 名可确定时，第一名仍有可能并列，不能用作唯一查询条件。
        fields = {}
        if len(ranking) == 1 or counts[ranking[0]] != counts[ranking[1]]:
            fields["first_region"] = ranking[0]
        return Result(required, evidence, fields)

    def region_distribution(self, days, region_level, **params):
        counts = self._regions(days, region_level, **params)
        if sum(counts.values()) != self._count(days, **params):
            raise ValueError("各地区合计与总只数不符")
        unit = {"province": "省", "city": "市", "district": "区"}[region_level]
        return Result({f"各{unit}只数": counts})

    def device_rank(self, days, top_n, species=None, **location):
        params = region_params(**location)
        if species:
            params["monitor_type"] = self.mosquitoes[species]["query_value"]
        # 多查一台，检查最后一个入榜名次是否并列。
        data = self._get("statistics/device-rank", start_time=f"{start_date(days)} 00:00:00",
                         end_time=f"{TODAY} 23:59:59", top_n=top_n + 1, **params)
        counts = {row["device_name"]: row["total_count"] for row in data["devices"]}
        names = top_names(counts, top_n)
        ranked = {name: counts[name] for name in names}
        if top_n == 1:
            return Result({"设备": names[0]}, {"设备只数": ranked})
        return Result({"设备名单": names}, {"按排名列出只数": ranked})

    def _habitat_counts(self, days, habitats, **params):
        filters = self._filters(**params)
        filters["habitat_codes"] = [self.habitats[name]["code"] for name in habitats]
        data = self._post("habitat-analysis", days, group_by="habitat", filters=filters)
        counts = {row["habitat_name"]: row["monitor_count"] for row in data["rows"]}
        if set(counts) != set(habitats):
            raise ValueError("生境对比缺少记录")
        return counts

    def habitat_total(self, days, habitat, **params):
        counts = self._habitat_counts(days, [habitat], **params)
        label = "监测只数" if params else habitat + "只数"
        return Result({label: counts[habitat]})

    def habitat_rank(self, days, habitats, **params):
        counts = self._habitat_counts(days, habitats, **params)
        return Result({"较多生境": top_names(counts)[0]}, {"各生境只数": counts})

    def _distribution(self, days, axes, **params):
        filters = self._filters(**params)
        data = self._post("environment/distribution", days, axes=axes, filters=filters)
        return {"、".join(row["interval_ids"]): row["monitor_count"] for row in data["groups"]}

    def temperature_distribution(self, days, intervals=None, **params):
        if intervals is None:
            counts = self._distribution(days, [axis("temp", TEMPERATURE)], **params)
            return Result({"温度区间": top_names(counts)[0]}, {"各档只数": counts})
        custom = axis("temp", intervals, custom=True)
        counts = self._distribution(days, [custom], **params)
        ordered = {item["id"]: counts[item["id"]] for item in custom["intervals"]}
        return Result({"各区间只数": ordered})

    def temperature_humidity_peak(self, days, **params):
        axes = [axis("temp", TEMPERATURE), axis("hum", HUMIDITY)]
        counts = self._distribution(days, axes, **params)
        winner = top_names(counts)[0]
        return Result({"温湿度组合": winner}, {"该组合只数": counts[winner], "命中组合总只数": sum(counts.values())})

    def _overview(self, **location):
        params = region_params(**location)
        data = self._get("dashboard/device/overview", **params)
        count = data["online_devices"] + data["offline_devices"]
        if count != data["monitor_devices"] + data["catch_devices"]:
            raise ValueError("设备类型合计与在线、离线合计不一致")
        return count, data

    def device_count(self, **location):
        count, snapshot = self._overview(**location)
        return Result({"当前设备台数": count}, {"在线": snapshot["online_devices"], "离线": snapshot["offline_devices"]})

    def device_types(self, **location):
        _, snapshot = self._overview(**location)
        return Result({"监测设备台数": snapshot["monitor_devices"], "捕蚊设备台数": snapshot["catch_devices"]})

    def device_location(self, device):
        row = self._device(device)
        area = [row[k] for k in ("province", "city", "district")]
        return Result({"部署地点": row["monitor_address"]}, {"行政区": area})

    def device_info(self, device):
        row = self._device(device)
        if row["status"] != 1 or not row["monitor_address"]:
            raise ValueError("需要可确认在线状态且有部署地址的设备，不能从未知状态码推断离线")
        kind = {"mosquito": "监测设备", "catch": "捕蚊设备"}[row["type"]]
        info = {"名称": row["name"], "类型": kind, "部署地点": row["monitor_address"], "当前状态": "在线"}
        evidence = {"设备编号": row["code"], "生境": row["area_type"], "内部ID": row["id"]}
        return Result({"设备信息": info}, evidence, {"device_id": row["id"]})

    def city_comparison(self, days, cities):
        comparison = {}
        breakdowns = {}
        for city in cities:
            counts, shares = self._composition(days, city=city)
            devices, _ = self._overview(city=city)
            comparison[city] = {"总只数": sum(counts.values()), "各蚊种占比%": shares, "当前设备台数": devices}
            breakdowns[city] = counts
        return Result(comparison, {"各市各蚊种只数": breakdowns})


# 只允许题库选择这里列出的业务方法，禁止调用内部查询函数。
METHODS = {
    method.__name__: method for method in (
        BusinessMethods.total, BusinessMethods.daily_counts, BusinessMethods.trend,
        BusinessMethods.period_change, BusinessMethods.species_share, BusinessMethods.species_composition,
        BusinessMethods.region_rank, BusinessMethods.region_distribution, BusinessMethods.device_rank,
        BusinessMethods.habitat_total, BusinessMethods.habitat_rank, BusinessMethods.temperature_distribution,
        BusinessMethods.temperature_humidity_peak, BusinessMethods.device_count, BusinessMethods.device_types,
        BusinessMethods.device_location, BusinessMethods.device_info, BusinessMethods.city_comparison,
    )
}


def resolve_params(params, previous):
    """普通参数直接使用，引用只从当前题已完成的步骤中取。"""
    resolved = {}
    for key, value in params.items():
        if isinstance(value, dict):
            if set(value) != {"from_step", "field"}:
                raise ValueError(f"{key} 引用需要 from_step 和 field")
            source = value["from_step"]
            name = value["field"]
            if type(source) is not int or source not in previous:
                raise ValueError(f"{key} 只能引用本题已完成的步骤")
            if name not in previous[source]:
                raise ValueError(f"步骤 {source} 没有可唯一确定的字段 {name}")
            value = previous[source][name]
        if value is None or value == "" or value == [] or isinstance(value, bool):
            raise ValueError(f"{key} 不可为空")
        if key in ("daily", "end"):
            raise ValueError(f"{key} 是方法内部参数")
        if key in ("days", "top_n") and (type(value) is not int or value < 1):
            raise ValueError(f"{key} 必须是正整数")
        resolved[key] = value
    return resolved


def required_label(label, params, number, multiple, combined):
    """沿用裁判可见的中文字段名，补充条件不占用业务问题编号。"""
    if not multiple:
        if combined and label == "监测只数":
            return "总只数"
        return label
    prefix = {1: "第一轮", 2: "第二轮"}.get(number, f"第{number}轮")
    if label == "设备信息":
        return prefix
    if label == "监测只数" and "province" in params:
        return prefix + params["province"] + "只数"
    return prefix + label


def check_breakdowns(required, evidence):
    """同一份综合报告中的蚊种、地区和逐日明细均应与总只数吻合。"""
    if "总只数" not in required:
        return
    for key in ("各蚊种只数", "逐日只数", "各市只数", "各区只数", "各省只数"):
        counts = evidence.get(key, required.get(key))
        if counts is not None and sum(counts.values()) != required["总只数"]:
            raise ValueError(f"{key}合计与总只数不符，请核对各步骤的查询条件")


def validate_dialogue(case):
    dialogue = case["dialogue"]
    if not isinstance(dialogue, list) or not dialogue:
        raise ValueError(f"{case['id']} 缺少对话剧本")
    number = 1
    for index, turn in enumerate(dialogue):
        label = f"{case['id']} 对话第 {index + 1} 轮"
        if type(turn.get("question_number")) is not int or turn["question_number"] != number:
            raise ValueError(f"{label} 的 question_number 应为 {number}")
        if not isinstance(turn.get("user"), str) or not turn["user"].strip():
            raise ValueError(f"{label} 缺少用户消息")
        action = turn.get("expected_action")
        if action == "clarify_parameters":
            if turn.get("required_parameters") != ["date"]:
                raise ValueError(f"{label} 当前仅支持补日期")
            if index + 1 == len(dialogue) or dialogue[index + 1].get("user") != "最近7天":
                raise ValueError(f"{label} 下一轮须补最近7天")
            # 补日期不增加业务问题编号。
            continue
        if action == "clarify_intent":
            if not isinstance(turn.get("user_intent"), str) or not turn["user_intent"].strip():
                raise ValueError(f"{label} 缺少 user_intent")
            # 澄清回复可以是当前原题的补充，也可以直接使用下一条原题。
            if index + 1 < len(dialogue) and dialogue[index + 1].get("question_number") == number:
                continue
        elif action != "answer":
            raise ValueError(f"{label} 的 expected_action 无效")
        number += 1
    if dialogue[-1]["expected_action"] != "answer":
        raise ValueError(f"{case['id']} 剧本须以业务回答结束")


def calculate(methods, case):
    steps = case.get("reference")
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"{case['id']} 缺少 reference 计算步骤")
    validate_dialogue(case)
    questions = case["dialogue"][-1]["question_number"]
    answer_questions = set()
    date_questions = set()
    for turn in case["dialogue"]:
        if turn["expected_action"] == "answer":
            answer_questions.add(turn["question_number"])
        elif turn["expected_action"] == "clarify_parameters":
            date_questions.add(turn["question_number"])
    previous = {}
    required = {}
    evidence = {}
    last_question = 0
    for index, step in enumerate(steps, 1):
        try:
            if set(step) != {"step", "question_number", "method", "params"}:
                raise ValueError("请检查 step、question_number、method、params")
            if type(step["step"]) is not int or step["step"] != index:
                raise ValueError("step 须从 1 开始连续递增")
            number = step["question_number"]
            if type(number) is not int or not 1 <= number <= questions:
                raise ValueError("question_number 超出预设问题范围")
            if not last_question <= number <= last_question + 1:
                raise ValueError("question_number 须按原题顺序填写")
            last_question = number
            method = step["method"]
            if method not in METHODS:
                raise ValueError(f"未知计算方法 {method}")
            if not isinstance(step["params"], dict):
                raise ValueError("params 必须是对象")
            params = resolve_params(step["params"], previous)
            if number in date_questions and "days" in params and params["days"] != 7:
                raise ValueError("日期须与模拟用户的最近7天一致")
            result = METHODS[method](methods, **params)
            previous[index] = result.fields
            for label, value in result.required.items():
                key = required_label(label, params, number, questions > 1, len(steps) > 1)
                if number not in answer_questions:
                    # 本问只须澄清意图，保留结果用于后续计算及核实额外事实。
                    evidence[key + label] = value
                    continue
                if key in required:
                    raise ValueError(f"重复必答字段 {key}")
                required[key] = value
            if evidence.keys() & result.evidence.keys():
                raise ValueError("步骤之间的核查依据重名")
            evidence.update(result.evidence)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{case['id']} 步骤 {index}：{exc}") from exc
    if last_question != questions:
        raise ValueError(f"{case['id']} 存在未配置计算步骤的业务问题")
    check_breakdowns(required, evidence)
    # 综合题先展示各蚊种原始计数，再展示时间序列和拟合依据。
    if "各蚊种只数" in evidence:
        evidence = {"各蚊种只数": evidence["各蚊种只数"], **evidence}
    return {"required": required, "evidence": evidence}


def generate(data_dir=DATA_DIR):
    cases = load_cases()
    results = []
    with MockClient(data_dir) as client:
        latest, = client.db.execute("SELECT max(observed_at) FROM observations").fetchone()
        if latest is None or latest > AS_OF:
            raise ValueError("没有监测记录或模拟记录晚于评测时刻，请检查数据快照")
        methods = BusinessMethods(client)
        for case in cases.values():
            answer = calculate(methods, case)
            item = dict(case)
            del item["reference"]
            item.update(answer)
            results.append(item)

    hashes = {}
    for path in sorted(data_dir.glob("*.csv")):
        hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "as_of": AS_OF.isoformat(), "timezone": "Asia/Shanghai", "csv_sha256": hashes,
        "rules": [
            "每题只计一次。各轮必答项全部正确且额外事实准确、有依据才得 1 分，否则得 0 分。evidence 仅用于核对。",
            "按照各轮预期行动。需要补充信息必须使用 ask_clarification，不重复询问。答完后的可选建议用文字表达。",
            "计数必须准确。百分比和平均值从原始计数按指定位数或实际展示位数四舍五入，恰好一半时远离零。指定精度时也核对格式。",
            "趋势只需总体方向。完整日回归变化幅度在 ±5% 以内含端点为基本持平。总量和明细含今天截至评测时刻的数据。",
        ],
        "cases": results,
    }


if __name__ == "__main__":
    result = generate()
    save_json(OUTPUT, result)
    print(f"已生成 {len(result['cases'])} 道标准答案，保存到 {OUTPUT}")
