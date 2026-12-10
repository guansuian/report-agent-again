# 报表工具与接口

## 工具接口目录

| 工具 | 主要接口 | 使用方式 |
| --- | --- | --- |
| `species_compose` | `GET /api/v1/statistics/species-compose` | 不传 `time_unit`，查询整段时间的总量与构成 |
| `species_trend` | `GET /api/v1/statistics/species-compose` | 传入 `time_unit`，查询按时间分组的趋势 |
| `region_analysis` | `POST /api/v1/statistics/region-analysis` | 按地区层级统计和排名 |
| `habitat_analysis` | `POST /api/v1/statistics/habitat-analysis` | 查询生境汇总、蚊种构成或趋势 |
| `environment_distribution` | `POST /api/v1/statistics/environment/distribution` | 按自定义环境区间统计分布 |
| `environment_correlation` | `POST /api/v1/statistics/environment/correlation` | 分析环境均值与监测数量的相关性 |
| `period_compare` | `POST /api/v1/statistics/period-compare` | 比较本期与对比期 |
| `device_rank` | `GET /api/v1/statistics/device-rank` | 查询设备监测数量排名 |
| `device_list` | `GET /api/v1/device/list` | 查询设备明细与内部 ID |
| `device_overview` | `GET /api/v1/dashboard/device/overview` | 查询当前设备数量与运行情况 |
| `dictionaries` | `GET /api/v1/agent/dictionaries` | 固定 `kind=habitat`，查询生境字典 |
| `mosquito_dictionaries` | `GET /api/v1/agent/dictionaries` | 固定 `kind=mosquito`，查询蚊属与蚊种字典 |

## 接口用法

### 蚊种总量、构成与趋势：`GET /api/v1/statistics/species-compose`

作用：查询指定时间和筛选范围内的蚊虫监测总量、蚊种构成，以及按时间分组的数量变化。

注意：需要起止日期，构成工具不传 `time_unit`、趋势工具传入该参数，查询某蚊种占全部蚊种的比例时不能先筛选该蚊种。

### 区域分析：`POST /api/v1/statistics/region-analysis`

作用：按省、市、区县或街道分组，查询监测总量、设备平均量、占比及排名。

注意：需要起止日期和 `region_level`，地区名称由工具校验后转换为编码，`top_n=0` 仍受分页限制，占比分母是排名截取和分页前的完整统计范围。

### 生境分析：`POST /api/v1/statistics/habitat-analysis`

作用：按生境、生境与蚊种、时间与生境、时间与生境及蚊种四种方式分组，查询汇总、构成或趋势。

注意：需要起止日期，趋势还需填写 `time_unit`，生境与蚊种筛选使用字典代码，不指定生境时查询全部可见生境，分页结果不能当作全部结果。

### 环境区间分布：`POST /api/v1/statistics/environment/distribution`

作用：按温度、湿度等指标的自定义区间，统计监测数量与占比，支持单指标分布和两个指标的联合分组。

注意：需要起止日期和明确区间，同一指标的所有区间放在同一个轴内，区间不能重叠，默认包含下限且不包含上限。

单侧数值边界已足以定义区间：例如“湿度最低40%”传 `lower=40, upper=null`；“湿度最高到80%，不包括80%”传 `lower=null, upper=80, upper_inclusive=false`，不追问另一侧。不自行用0或100补齐。没有说明区间、条件有歧义或多个区间重叠时仍需追问；缺少查询日期时仍按日期要求追问。

### 环境相关性：`POST /api/v1/statistics/environment/correlation`

作用：把同一设备、同一小时或天的环境均值与蚊虫监测数量配对，计算 Pearson 线性相关系数。

注意：需要起止日期和环境指标，`sensor_range` 筛选的是环境均值，返回 `null` 表示无法计算而不是零，相关性不能解释为因果关系。

### 周期比较：`POST /api/v1/statistics/period-compare`

作用：比较指定本期和对比期的蚊虫监测数量，返回差值与增长率。

注意：必须明确两段日期且两期共用筛选条件，增长率 `25` 表示 `25%`，返回 `null` 时需结合 `growth_reason` 解释。

### 设备排名：`GET /api/v1/statistics/device-rank`

作用：查询指定时间和筛选范围内监测数量最多的前 N 条设备排名。

注意：需要起止日期，`top_n` 默认 10，多蚊种合计后排名，`dev_ids` 必须是内部 ID，榜单中同一设备可能重复出现。

### 设备查询：`GET /api/v1/device/list`

作用：按设备名称或编号关键词、地区及租户查询当前设备，返回包含内部 ID 的分页明细列表。

注意：不需要日期，工具的 `keyword` 实际传给接口的 `code` 参数，后续统计使用返回的 `id` 而不是设备编号，多台匹配时需先确认目标。

### 设备概览：`GET /api/v1/dashboard/device/overview`

作用：查询当前设备总数、运行和不运行数量，以及不同设备类型的统计。

注意：不需要日期且不提供历史状态，接口一次返回各设备类型的统计，工具的 `device_type` 和 `chart_type` 只控制本地展示，不传给该接口。

### 生境与蚊种字典：`GET /api/v1/agent/dictionaries`

作用：通过 `kind=habitat` 查询生境名称和代码，通过 `kind=mosquito` 查询蚊属、蚊种名称和代码，支持关键词模糊查询与分页。

注意：工具固定传入 `contract_version=agent-data-v1`，生境按平铺列表处理、蚊属需继续查询具体蚊种，新统计接口使用 `code` 而不是 `query_value`，多个候选不能默认选第一项。

## 共用地区接口

### 地区树：`GET /api/v1/agent/regions`

作用：由公共函数 `get_region_tree()` 获取当前账号可见的地区树，供上述需要地区校验的工具定位地区及读取编码。

注意：它不是独立注册的 AI 工具，地区名称按全称精确匹配，同名地区需要结合上级地区确定，不能把“深圳”直接当作“深圳市”。
