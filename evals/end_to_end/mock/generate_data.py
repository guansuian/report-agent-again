"""生成报表 Agent 第 0 批共用的五张模拟数据表。

在项目根目录执行 python evals/end_to_end/mock/generate_data.py。
重复执行会覆盖脚本旁 data/ 下的同名 CSV。数据仅用于测试，不代表真实监测结果。
第 0 批的三个趋势样例：星尘X2-0543 近 7 天下降，深圳近 7 天上升，
广东白纹伊蚊近 30 天基本持平。实际判分仍需从 CSV 独立计算。
"""

import csv
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path


DATA_DIR = Path(__file__).resolve().parent / "data"
SEED = 20261217
BEIJING = timezone(timedelta(hours=8))
AS_OF = datetime(2026, 12, 17, 15, tzinfo=BEIJING)
DAYS = 60

PROVINCES = {"440000": "广东省", "350000": "福建省", "330000": "浙江省"}
CITIES = {
    "440300": "深圳市", "440100": "广州市",
    "350100": "福州市", "350200": "厦门市",
    "330100": "杭州市", "330200": "宁波市",
}
HABITATS = {
    "park": "公园", "hospital": "医院", "school": "学校",
    "urban": "城镇居民区", "rural": "农村居民区", "site": "建筑工地",
}

# 每区列出的每个生境对应一台监测设备。捕蚊设备按城市另加。
DISTRICTS = [
    ("440305", "南山区", ["park", "school", "urban"]),
    ("440304", "福田区", ["hospital", "site", "hospital"]),
    ("440106", "天河区", ["park", "hospital"]),
    ("440104", "越秀区", ["school", "urban"]),
    ("350102", "鼓楼区", ["park", "hospital"]),
    ("350103", "台江区", ["rural", "site"]),
    ("350203", "思明区", ["park", "school"]),
    ("350206", "湖里区", ["rural"]),
    ("330106", "西湖区", ["park", "hospital"]),
    ("330102", "上城区", ["urban", "rural"]),
    ("330203", "海曙区", ["park", "school"]),
    ("330212", "鄞州区", ["urban"]),
]

GENERA = {"G01": "伊蚊属", "G02": "库蚊属", "G03": "按蚊属", "G04": "阿蚊属"}
# 模拟编码仅用于关联。旧接口的查询值沿用项目 species_names.py 中的拉丁名。
SPECIES = [
    ("S01", "白纹伊蚊", "G01", "Aedes albopictus"),
    ("S02", "埃及伊蚊", "G01", "Aedes aegypti"),
    ("S03", "致倦库蚊", "G02", "Culex quinquefasciatus"),
    ("S04", "淡色库蚊", "G02", "Culex pipiens pallens"),
    ("S05", "三带喙库蚊", "G02", "Culex tritaeniorhynchus Giles"),
    ("S06", "中华按蚊", "G03", "Anopheles sinensis Wiedemann"),
    ("S07", "骚扰阿蚊", "G04", "Armigeres subalbatus"),
]

# 合成测试权重，按 S01 至 S07 排列。相邻城市的总量和蚊种构成不同。
CITY_WEIGHTS = {
    "440300": [11, 4, 8, 5, 6, 3, 1],
    "440100": [8, 3, 12, 5, 4, 6, 2],
    "350100": [6, 3, 7, 5, 4, 2, 1],
    "350200": [7, 4, 5, 2, 3, 2, 1],
    "330100": [4, 2, 6, 7, 3, 4, 1],
    "330200": [3, 1, 5, 6, 4, 3, 2],
}

# (温度、相对湿度、模拟数量倍率)。覆盖各档、半单位取整边界和自定义区间空隙。
# 让记录最多的区间与监测只数最多的区间不同，便于发现误用 COUNT 的情况。
READINGS = [
    (0, 0, 0.4), (12, 36, 0.5), (14, 100, 0.4), (14.9, 65, 0.5), (15, 80, 0.6),
    (15.3, 90, 0.5), (15.5, 91, 0.8), (15.6, 35, 0.7), (16, 35.5, 0.8),
    (18, 50, 0.9), (19, 51, 0.9), (20, 65.5, 0.9), (22, 80.5, 0.8),
    (23, 90.5, 0.7), (24.9, 100, 0.8), (25, 66, 1.0), (25.4, 50.5, 0.9),
    (25.5, 35, 1.4), (26, 40, 1.3), (27, 60, 1.5), (28, 70, 1.6),
    (28, 85, 2.4), (29, 99, 1.3), (29.9, 71, 1.6), (30, 88, 2.2),
    (30.5, 25, 1.0), (31, 45, 1.1), (32, 55, 0.9), (33, 67, 1.1),
    (34, 81, 1.0), (35, 95, 1.0), (35.5, 32, 0.6), (36, 75, 0.5),
    (37, 38, 0.6), (38, 58, 0.6), (39, 82, 0.5), (40, 92, 0.4),
]


def build_regions():
    rows = []
    for code, name in PROVINCES.items():
        rows.append((code, name, "province", ""))
    for code, name in CITIES.items():
        rows.append((code, name, "city", code[:2] + "0000"))
    for code, name, _ in DISTRICTS:
        rows.append((code, name, "district", code[:4] + "00"))
    return rows


def build_devices():
    devices = []
    # 这里预设当前快照，不用未知的状态码推断真实设备是否离线。
    offline_ids = {106, 114, 121, 124, 203, 206}
    monitor_id = 101
    catch_id = 201
    cities_with_catcher = set()
    for district, district_name, habitats in DISTRICTS:
        city = district[:4] + "00"
        address = CITIES[city] + district_name
        for habitat in habitats:
            # 第一台设备的内部 ID 为 101，名称后缀从 0543 开始。
            number = 543 + (monitor_id - 101)
            devices.append({
                "id": monitor_id, "code": f"MON-{monitor_id:05d}",
                "name": f"星尘X2-{number:04d}", "type": "mosquito",
                "region_code": district, "habitat_code": habitat,
                "monitor_address": f"{address}模拟{HABITATS[habitat]}{monitor_id}号点",
            })
            monitor_id += 1

        if city not in cities_with_catcher:
            devices.append({
                "id": catch_id, "code": f"CAT-{catch_id:05d}",
                "name": f"捕蚊设备-{catch_id}", "type": "catch",
                "region_code": district, "habitat_code": "park",
                "monitor_address": f"{address}模拟公园{catch_id}号点",
            })
            catch_id += 1
            cities_with_catcher.add(city)

    for device in devices:
        online = device["id"] not in offline_ids
        device["status"] = 1 if online else 2
        device["is_online"] = online
    return devices


def daily_factor(device_id, city, days_ago):
    """设置不同走势，避免把单台设备的趋势误当成整个城市的趋势。"""
    if device_id == 101:
        return 0.7 + min(days_ago, 6) * 0.13
    if city == "440300":
        return 1.8 - min(days_ago, 10) * 0.1
    if city == "440100":
        return 0.85 + min(days_ago, 29) * 0.011
    return 1.0


def generate_records(devices):
    rng = random.Random(SEED)
    monitors = [device for device in devices if device["type"] == "mosquito"]
    record_id = 0
    for day in range(DAYS):
        days_ago = DAYS - 1 - day
        date = AS_OF - timedelta(days=days_ago)
        for hour in (0, 15, 21):
            observed_at = date.replace(hour=hour)
            if observed_at > AS_OF:
                continue
            for device in monitors:
                device_id = device["id"]
                # 保留一台近期无记录的监测设备，区分当前设备数和有效设备数。
                if device_id == 106 and days_ago < 7:
                    continue
                if not device["is_online"] and observed_at == AS_OF:
                    continue
                city = device["region_code"][:4] + "00"
                trend = daily_factor(device_id, city, days_ago)
                temp, hum, multiplier = rng.choice(READINGS)
                for species, weight in zip(SPECIES, CITY_WEIGHTS[city], strict=True):
                    code = species[0]
                    # 公园与其他生境的白纹伊蚊占比不同。
                    if device["habitat_code"] == "park" and code == "S01":
                        weight *= 1.7
                    sex = rng.choice((1, 2))
                    noise = rng.uniform(0.8, 1.2)
                    count = round(weight * trend * multiplier * noise)
                    record_id += 1
                    yield (record_id, observed_at.isoformat(), device_id, code, sex, count, temp, hum)


def write_csv(filename, fields, rows):
    path = DATA_DIR / filename
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(fields)
        count = 0
        for row in rows:
            writer.writerow(row)
            count += 1
    print(f"{filename}：{count} 行")


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    regions = build_regions()
    write_csv("regions.csv", ["code", "name", "level", "parent_code"], regions)

    habitats = [(code, name, name) for code, name in HABITATS.items()]
    write_csv("habitats.csv", ["code", "name", "query_value"], habitats)

    mosquitoes = [(code, name, "genus", "", "") for code, name in GENERA.items()]
    for code, name, parent, latin_name in SPECIES:
        mosquitoes.append((code, name, "species", parent, latin_name))
    write_csv("mosquitoes.csv", ["code", "name", "level", "parent_code", "query_value"], mosquitoes)

    devices = build_devices()
    device_fields = list(devices[0])
    device_rows = [[device[field] for field in device_fields] for device in devices]
    write_csv("devices.csv", device_fields, device_rows)
    fields = ["record_id", "observed_at", "device_id", "mosquito_code", "sex", "monitor_count", "temp", "hum"]
    write_csv("records.csv", fields, generate_records(devices))


if __name__ == "__main__":
    main()
