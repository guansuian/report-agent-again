"""第 0 批离线业务接口。每个客户端从 5 张 CSV 读取一次数据，不发送 HTTP 请求。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import duckdb

from core.clients import CompanyClientError


DATA_DIR = Path(__file__).resolve().parent / "data"
VERSION = "agent-data-v1"
UNITS = {"temp": "℃", "hum": "%"}
TIME_FORMATS = {"hour": "%H", "day": "%Y-%m-%d", "week": "%G-%V", "month": "%Y-%m", "year": "%Y"}


def _require(condition, message):
    if not condition:
        raise CompanyClientError(message, code=20005)


def _page(rows, query):
    size = query.get("page_size", 20)
    page = query.get("page", 1)
    _require(page > 0 and size > 0, "页码和每页数量必须为正数。")
    start = (page - 1) * size
    return rows[start:start + size]


def _percent(count, total):
    if total == 0:
        return None
    return count * 100 / total


def _interval(sensor, limits, args):
    """返回 SQL 条件。列名限于第 0 批的两个指标，边界值通过参数绑定。"""
    _require(sensor in UNITS, "第 0 批只提供温度和湿度数据。")
    parts = [f"{sensor} IS NOT NULL"]
    if limits.get("lower") is not None:
        operator = ">=" if limits.get("lower_inclusive", True) else ">"
        parts.append(f"{sensor} {operator} ?")
        args.append(limits["lower"])
    if limits.get("upper") is not None:
        operator = "<=" if limits.get("upper_inclusive", False) else "<"
        parts.append(f"{sensor} {operator} ?")
        args.append(limits["upper"])
    return " AND ".join(parts)


def _legacy_where(query):
    """设备接口和旧统计接口用地区名称、拉丁名及逗号分隔的设备 ID。"""
    parts = ["TRUE"]
    args = []
    _require("tenant_id" not in query and "street" not in query, "第 0 批没有租户或街道明细。")
    for key in ("province", "city", "district", "sex", "device_type"):
        if key in query:
            parts.append(f"{key} = ?")
            args.append(query[key])
    for key, column in (("monitor_type", "latin_name"), ("dev_ids", "device_id"), ("dev_names", "device_name")):
        if key in query:
            values = query[key].split(",")
            if key == "dev_ids":
                values = [int(value) for value in values]
            parts.append(f"{column} IN ?")
            args.append(values)
    if "code" in query:
        parts.append("(contains(device_code, ?) OR contains(device_name, ?))")
        args.extend([query["code"], query["code"]])
    return " AND ".join(parts), args


def _filters(filters):
    """新接口同字段多选取并集，跨字段取交集。地区沿父节点匹配，不展开重复行。"""
    parts = ["TRUE"]
    args = []
    columns = {"dev_ids": "device_id", "sexes": "sex", "mosquito_codes": "mosquito_code",
               "habitat_codes": "habitat_code"}
    for key, values in filters.items():
        if key == "region_codes":
            parts.append("(province_code IN ? OR city_code IN ? OR district_code IN ?)")
            args.extend([values, values, values])
        elif key in columns:
            parts.append(f"{columns[key]} IN ?")
            args.append(values)
        elif key == "environment_filters":
            for item in values:
                parts.append(_interval(item["sensor_type"], item, args))
        else:
            raise CompanyClientError(f"第 0 批没有该筛选字段：{key}", code=20005)
    return " AND ".join(parts), args


def _period(period, *, inclusive_end=False):
    """GET 的北京时间截止秒计入统计，POST 的带时区结束时刻不计入。"""
    start = datetime.fromisoformat(period["start_time"])
    end = datetime.fromisoformat(period["end_time"])
    _require(start <= end if inclusive_end else start < end, "查询起止时间无效。")
    comparison = "<=" if inclusive_end else "<"
    return f"observed_at >= ? AND observed_at {comparison} ?", [start, end]


class MockClient:
    """使用 with MockClient() as client, use_company_access(client, None) 绑定到当前会话。"""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.db = duckdb.connect(":memory:", config={"threads": 2})
        try:
            self.db.execute("SET TimeZone = 'Asia/Shanghai'")
            self._load(Path(data_dir))
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def _load(self, directory):
        # 强制把编码、编号按文本读入，防止数字形态的代码被推断为整数。
        for name in ("regions", "devices", "habitats", "mosquitoes", "records"):
            path = directory / f"{name}.csv"
            self.db.execute(f"CREATE TABLE {name} AS SELECT * FROM read_csv(?, all_varchar=true)", [str(path)])

        # 设备快照独立于监测明细，没有记录的设备也能查到。
        self.db.execute("""
            CREATE TABLE inventory AS
            SELECT d.id::BIGINT AS device_id, d.name AS device_name, d.code AS device_code,
                   d.type AS device_type, d.status::INTEGER AS status, d.is_online::BOOLEAN AS is_online,
                   d.monitor_address, h.code AS habitat_code, h.name AS habitat_name,
                   p.code AS province_code, p.name AS province, c.code AS city_code, c.name AS city,
                   r.code AS district_code, r.name AS district
            FROM devices d JOIN regions r ON d.region_code = r.code
            JOIN regions c ON r.parent_code = c.code JOIN regions p ON c.parent_code = p.code
            JOIN habitats h ON d.habitat_code = h.code
        """)
        self.db.execute("""
            CREATE TABLE observations AS
            SELECT i.*, m.code AS mosquito_code, m.name AS mosquito_name, m.query_value AS latin_name,
                   r.observed_at::TIMESTAMPTZ AS observed_at, r.sex::INTEGER AS sex,
                   r.monitor_count::BIGINT AS monitor_count, r.temp::DOUBLE AS temp, r.hum::DOUBLE AS hum
            FROM records r JOIN inventory i ON r.device_id::BIGINT = i.device_id
            JOIN mosquitoes m ON r.mosquito_code = m.code AND m.level = 'species'
        """)
        for source, joined in (("devices", "inventory"), ("records", "observations")):
            counts = self._rows(f"SELECT (SELECT count(*) FROM {source}) AS expected, count(*) AS actual FROM {joined}")
            if counts[0]["actual"] != counts[0]["expected"]:
                raise ValueError(f"{source}.csv 关联后行数不一致，请检查字典和外键。")

    def _rows(self, sql, args=()):
        # 同步工具可能被不同线程并行调用，不能共用同一个结果游标。
        with self.db.cursor() as cursor:
            cursor.execute(sql, args)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    def get(self, path, *, params=None):
        routes = {
            "/api/v1/agent/regions": self._regions,
            "/api/v1/agent/dictionaries": self._dictionary,
            "/api/v1/device/list": self._devices,
            "/api/v1/dashboard/device/overview": self._overview,
            "/api/v1/statistics/species-compose": self._species,
            "/api/v1/statistics/device-rank": self._device_rank,
        }
        _require(path in routes, f"第 0 批未模拟 GET {path}")
        data = routes[path](params or {})
        return {"code": 200, "message": "成功", "data": data}

    def post(self, path, *, json):
        routes = {
            "/api/v1/statistics/region-analysis": self._regional,
            "/api/v1/statistics/habitat-analysis": self._habitat,
            "/api/v1/statistics/period-compare": self._compare,
            "/api/v1/statistics/environment/distribution": self._environment,
        }
        _require(path in routes, f"第 0 批未模拟 POST {path}")
        _require(json.get("contract_version") == VERSION, "统计接口版本不一致。")
        data = routes[path](json)
        data.update(contract_version=VERSION, applied_query=json)
        return {"code": 200, "message": "成功", "data": data}

    def _regions(self, query):
        rows = self._rows("SELECT * FROM regions ORDER BY code")
        nodes = {row["code"]: dict(row, children=[]) for row in rows}
        roots = []
        for node in nodes.values():
            parent = node.pop("parent_code")
            if parent:
                nodes[parent]["children"].append(node)
            else:
                roots.append(node)
        return {"list": roots}

    def _dictionary(self, query):
        _require(query.get("contract_version") == VERSION, "字典接口版本不一致。")
        if query["kind"] == "habitat":
            rows = self._rows("""
                SELECT *, 'habitat' AS level, NULL AS parent_code, false AS has_children
                FROM habitats ORDER BY code
            """)
        else:
            _require(query["kind"] == "mosquito", "未知字典类型。")
            rows = self._rows("""
                SELECT m.*, EXISTS(SELECT 1 FROM mosquitoes s WHERE s.parent_code=m.code) AS has_children
                FROM mosquitoes m ORDER BY code
            """)
        items = []
        for row in rows:
            if "parent_code" in query and row["parent_code"] != query["parent_code"]:
                continue
            if query.get("keyword", "") in row["name"]:
                items.append(dict(row, aliases=[]))
        return {"contract_version": VERSION, "version": "mock-0", "applied_query": query,
                "total": len(items), "items": _page(items, query)}

    def _devices(self, query):
        where, args = _legacy_where(query)
        rows = self._rows(f"""
            SELECT device_id AS id, device_code AS code, device_name AS name, device_type AS type,
                   province, city, district, NULL AS street, monitor_address, habitat_name AS area_type, status
            FROM inventory WHERE {where} ORDER BY device_id
        """, args)
        return {"total": len(rows), "list": _page(rows, query)}

    def _overview(self, query):
        where, args = _legacy_where(query)
        rows = self._rows(f"""
            SELECT count(*) FILTER (is_online) AS online_devices,
                   count(*) FILTER (NOT is_online) AS offline_devices,
                   count(*) FILTER (device_type='mosquito') AS monitor_devices,
                   count(*) FILTER (device_type='mosquito' AND is_online) AS online_monitor_devices,
                   count(*) FILTER (device_type='catch') AS catch_devices,
                   count(*) FILTER (device_type='catch' AND is_online) AS online_catch_devices
            FROM inventory WHERE {where}
        """, args)
        return rows[0]

    def _species(self, query):
        where, args = _legacy_where(query)
        period, dates = _period(query, inclusive_end=True)
        unit = query.get("time_unit")
        _require(unit is None or unit in TIME_FORMATS, "不支持的时间粒度。")
        point = f"strftime(observed_at, '{TIME_FORMATS[unit]}')" if unit else "NULL"
        rows = self._rows(f"""
            SELECT {point} AS time_point, latin_name AS monitor_type, sum(monitor_count) AS count
            FROM observations WHERE {where} AND {period}
            GROUP BY ALL ORDER BY time_point, count DESC, monitor_type
        """, args + dates)
        if not unit:
            total = sum(row["count"] for row in rows)
            for row in rows:
                del row["time_point"]
                row["ratio"] = _percent(row["count"], total)
            return {"species": rows}

        points = {}
        for row in rows:
            time = row.pop("time_point")
            point = points.setdefault(time, {"time_point": time, "total_count": 0, "species": []})
            point["total_count"] += row["count"]
            point["species"].append(row)
        return {"trend_points": list(points.values())}

    def _device_rank(self, query):
        where, args = _legacy_where(query)
        period, dates = _period(query, inclusive_end=True)
        rows = self._rows(f"""
            SELECT device_id, device_name, monitor_address, sum(monitor_count) AS total_count
            FROM observations WHERE {where} AND {period}
            GROUP BY ALL ORDER BY total_count DESC, device_id LIMIT ?
        """, args + dates + [query.get("top_n", 10)])
        # 设备榜的分母只包含入榜设备，和地区排名不同。
        total = sum(row["total_count"] for row in rows)
        for rank, row in enumerate(rows, 1):
            row["rank"] = rank
            row["ratio"] = _percent(row["total_count"], total) if total else 0
        return {"devices": rows}

    def _group_totals(self, query, dimensions, *, time_unit=None):
        """区域和生境共用同一批筛选结果计算监测量和去重设备数。"""
        filters = query.get("filters", {})
        where, args = _filters(filters)
        period, dates = _period(query)
        bucket = ""
        if time_unit:
            _require(time_unit in ("hour", "day", "week", "month"), "不支持的生境趋势粒度。")
            bucket = f"""date_trunc('{time_unit}', observed_at) AS bucket_start,
                         bucket_start + INTERVAL '1 {time_unit}' AS bucket_end,"""
        rows = self._rows(f"""
            SELECT {dimensions}, {bucket} sum(monitor_count) AS monitor_count,
                   count(DISTINCT device_id) AS valid_device_count
            FROM observations WHERE {where} AND {period}
            GROUP BY ALL ORDER BY ALL
        """, args + dates)

        if query.get("include_zero"):
            # 无记录分组从设备清单枚举，不能用监测记录反推设备的存在。
            scope = {k: v for k, v in filters.items() if k in ("region_codes", "habitat_codes", "dev_ids")}
            condition, values = _filters(scope)
            source = "inventory"
            if "mosquito_code" in dimensions:
                source += " CROSS JOIN (SELECT code AS mosquito_code, name AS mosquito_name FROM mosquitoes WHERE level='species')"
                if "mosquito_codes" in filters:
                    condition += " AND mosquito_code IN ?"
                    values.append(filters["mosquito_codes"])
            candidates = self._rows(f"SELECT DISTINCT {dimensions} FROM {source} WHERE {condition} ORDER BY ALL", values)
            for candidate in candidates:
                if not any(candidate.items() <= row.items() for row in rows):
                    rows.append(dict(candidate, monitor_count=0, valid_device_count=0))

        for row in rows:
            devices = row["valid_device_count"]
            row["avg_monitor_count"] = row["monitor_count"] / devices if devices else None
        return rows

    @staticmethod
    def _rank_page(rows, query):
        """先按整个查询范围排序，再截取前 N 名，最后分页。"""
        metric = query.get("sort_by", "monitor_count")
        order = query.get("sort_order", "desc")
        _require(metric in ("monitor_count", "avg_monitor_count"), "未知排名指标。")
        _require(order in ("asc", "desc"), "未知排序方式。")
        ranked = [row for row in rows if row[metric] is not None]
        ranked.sort(key=lambda row: row[metric], reverse=order == "desc")
        ranked.extend(row for row in rows if row[metric] is None)
        if query.get("top_n"):
            ranked = ranked[:query["top_n"]]
        for rank, row in enumerate(ranked, 1):
            row["rank"] = rank
        return _page(ranked, query), len(ranked)

    def _regional(self, query):
        level = query["region_level"]
        _require(level in ("province", "city", "district"), "第 0 批地区数据只到区县。")
        fields = f"{level}_code AS region_code, {level} AS region_name"
        rows = self._group_totals(query, fields)
        total = sum(row["monitor_count"] for row in rows)
        for row in rows:
            row["ratio"] = _percent(row["monitor_count"], total)
            row["data_status"] = "complete" if row["valid_device_count"] else "no_records"
        page, size = self._rank_page(rows, query)
        return {"regions": page, "total": size, "scope_monitor_count": total}

    def _habitat(self, query):
        group = query["group_by"]
        _require(group in ("habitat", "habitat_species", "time_habitat", "time_habitat_species"), "未知生境分组。")
        fields = "habitat_code, habitat_name"
        by_species = group.endswith("_species")
        if by_species:
            fields += ", mosquito_code, mosquito_name"
        unit = query["time_unit"] if group.startswith("time_") else None
        rows = self._group_totals(query, fields, time_unit=unit)

        # 拆分蚊种时只在同一生境内算构成，否则在同一时段内比较各生境。
        totals = {}
        for row in rows:
            if unit:
                row["bucket_start"] = row["bucket_start"].isoformat()
                row["bucket_end"] = row["bucket_end"].isoformat()
            else:
                row.update(bucket_start=None, bucket_end=None)
            if not by_species:
                row.update(mosquito_code=None, mosquito_name=None)
            key = (row["bucket_start"], row["habitat_code"] if by_species else None)
            totals[key] = totals.get(key, 0) + row["monitor_count"]
        for row in rows:
            key = (row["bucket_start"], row["habitat_code"] if by_species else None)
            row["ratio"] = _percent(row["monitor_count"], totals[key])
        if unit:
            rows.sort(key=lambda row: row["bucket_start"])
            return {"rows": rows, "total": len(rows)}
        page, size = self._rank_page(rows, query)
        return {"rows": page, "total": size}

    def _compare(self, query):
        where, args = _filters(query.get("filters", {}))

        def measure(period):
            condition, dates = _period(period)
            sql = f"SELECT sum(monitor_count) AS total FROM observations WHERE {where} AND {condition}"
            row = self._rows(sql, args + dates)[0]
            return row["total"], dates[1] - dates[0]

        current, duration = measure(query["current_period"])
        previous, prior_duration = measure(query["previous_period"])
        difference = growth = reason = None
        if current is None or previous is None:
            reason = "NO_RECORDS"
        else:
            difference = current - previous
            if previous == 0:
                reason = "PREVIOUS_PERIOD_ZERO"
            else:
                growth = _percent(difference, previous)
        return {"current_monitor_count": current, "previous_monitor_count": previous,
                "difference": difference, "growth_rate": growth, "growth_reason": reason,
                "equal_duration": duration == prior_duration}

    def _environment(self, query):
        # 在同一行明细上为每个轴划分区间，再按区间组合求和。
        axes = query["axes"]
        _require(1 <= len(axes) <= 2, "环境分布需要一到两个指标。")
        _require(len({axis["sensor_type"] for axis in axes}) == len(axes), "环境指标不能重复。")
        definitions = []
        expressions = []
        args = []
        for index, axis in enumerate(axes):
            sensor = axis["sensor_type"]
            _require(sensor in UNITS, "第 0 批只提供温度和湿度数据。")
            _require(axis["intervals"], "环境指标必须有区间。")
            cases = []
            for interval in axis["intervals"]:
                condition = _interval(sensor, interval, args)
                cases.append(f"WHEN {condition} THEN ?")
                args.append(interval["id"])
            expressions.append(f"CASE {' '.join(cases)} END AS axis_{index}")
            definitions.append(dict(axis, unit=UNITS[sensor]))

        where, values = _filters(query.get("filters", {}))
        period, dates = _period(query)
        order = "axis_0, axis_1" if len(axes) == 2 else "axis_0"
        rows = self._rows(f"""
            SELECT {', '.join(expressions)}, sum(monitor_count) AS monitor_count, count(*) AS record_count
            FROM observations WHERE {where} AND {period}
            GROUP BY ALL ORDER BY monitor_count DESC, {order}
        """, args + values + dates)
        groups = []
        excluded = 0
        for row in rows:
            ids = [row.pop(f"axis_{i}") for i in range(len(axes))]
            if None in ids:
                excluded += row["record_count"]
            else:
                groups.append(dict(row, interval_ids=ids))
        total = sum(row["monitor_count"] for row in groups)
        for row in groups:
            row["percentage"] = _percent(row["monitor_count"], total)
        quality = {"matched_record_count": sum(row["record_count"] for row in groups),
                   "excluded_record_count": excluded,
                   "reason": "缺失环境值或未落入指定区间" if excluded else None}
        return {"axes": definitions, "groups": groups, "matched_monitor_count": total, "quality": quality}
