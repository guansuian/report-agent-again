# 报表 Agent 端到端评测 · 第 0 批

已完成模拟数据、DuckDB 接口、24 道标准答案、答题执行器和任务完成度判分器。正式评测与复核结果如下。

## 第 3 版追问规则复测

运行 `batch0_20261217T135949Z_a947f034` 使用 `deepseek-flash`，仅复测下列两题。两题均可判定且通过，未重跑其他 22 题。两题共 3 轮输入、1 次追问审核、2 次整题判分。模拟用户没有调用模型。

| 原题 | 实际对话 | 结果 |
|---|---|---|
| 4-07 | 首轮使用 `ask_clarification` 询问“您想了解‘星尘X2-0543’的哪方面信息？”。审核通过后 Python 只发送一次第二问，沿用该设备，答出 932 只 | 通过 |
| 3.8-01 | 直接分析深圳近 7 天的 5,219 只蚊虫。完整日总体上升，列出 7 种蚊虫及占比，白纹伊蚊最高，约 31.2% | 通过 |

独立核对原始 CSV 后，监测量、占比和趋势一致。4-07 的“23:59”对应接口查询范围，实际快照只到当天 15:00。答卷没有声称已采集全天数据，保留原判。

[复测记录](../../artifacts/evals/end_to_end/runs/batch0_20261217T135949Z_a947f034/summary.json) · [4-07 答卷](../../artifacts/evals/end_to_end/runs/batch0_20261217T135949Z_a947f034/设备与数据关联查询/4-07.json) · [3.8-01 答卷](../../artifacts/evals/end_to_end/runs/batch0_20261217T135949Z_a947f034/综合分析查询/3.8-01.json)

## 第 0 批历史基线

本次运行 `batch0_20261217T085905Z_c4d456eb` 采用 `deepseek-flash` 答题、识别追问和判分，业务数据来自本地 DuckDB。固定业务时刻为北京时间 2026-12-17 15:00。24 道题共 32 轮输入，每题执行一次，全部可判定。只复核了两道初判失败题，均维持 0 分。

| 类型 | 通过 | 失败 | 任务成功率 |
|---|---:|---:|---:|
| 单轮 | 16 / 17 | 1 | 94.12% |
| 多轮 | 6 / 7 | 1 | 85.71% |
| 总体 | 22 / 24 | 2 | **91.67%** |

- **3.4-02 公园监测量**。已说“最近7天”，Agent 仍追问是否包含今天，执行器按重复追问规则停止。直接按公园设备汇总 12 月 11 日至 17 日 15 时的监测量得到 3,712 只。
- **3.5-07 自定义温度区间**。第一轮正确补齐了日期，第二轮把明确指定的区间当成平台默认档。按实测原值和左闭右开区间统计应为 567、2,309、3,564 只。按工具实参复算为 1,047、4,028、5,159 只，与错误回答一致。

这是第 0 批正常业务场景的基线，尚未设定达标线。本次运行产物保存在本机，详见[复核后成绩](../../artifacts/evals/end_to_end/runs/batch0_20261217T085905Z_c4d456eb/final_metrics.json)、[失败题复核](../../artifacts/evals/end_to_end/runs/batch0_20261217T085905Z_c4d456eb/review.json)和[初判与配置](../../artifacts/evals/end_to_end/runs/batch0_20261217T085905Z_c4d456eb/summary.json)。

## 在本地查一次

在已经安装本项目后端依赖的虚拟环境中，从仓库根目录执行。首次使用需安装 [DuckDB 依赖](requirements.txt)。

```sh
.venv/bin/python -m pip install -r evals/end_to_end/requirements.txt
.venv/bin/python -m pytest -q evals/end_to_end
```

以第 3.1-10 题“深圳市最近7天雌性白纹伊蚊有多少只？”为例，固定基准时刻为北京时间 2026-12-17 15:00。近期 7 天包含今天，工具显式传入 12 月 11 至 17 日。Mock 按实际参数查询，数据只生成到基准时刻。

```python
import json

from core.runtime.request_context import use_company_access
from core.tools.report.species_compose import species_compose
from evals.end_to_end.mock.client import MockClient

with MockClient() as client, use_company_access(client, None):
    reply = species_compose.invoke({
        "start_time": "2026-12-11",
        "end_time": "2026-12-17",
        "city": "深圳市",
        "species": "白纹伊蚊",
        "sex": "female",
    })
    print(json.loads(reply)["total_count"])  # 第 0 批固定数据为 1089 只
```

```mermaid
sequenceDiagram
    participant T as 现有报表工具
    participant M as MockClient
    participant D as 内存 DuckDB
    M->>D: 启动时载入五张 CSV 并关联设备、地区、生境、蚊种
    T->>M: GET 地区树
    M-->>T: 返回账号可见的省市区
    T->>M: GET 蚊种构成，带日期、地区、蚊种拉丁名、性别
    M->>D: 按条件筛选并对 monitor_count 求和
    D-->>M: 按蚊种分组的监测只数
    M-->>T: 返回接口协议中的 species 列表
```

[MockClient](mock/client.py) 实现与现有工具一致的 get 和 post 调用方式。它在当前进程使用 DuckDB 内存库，每次查询使用独立游标。无需公司令牌、数据库服务或 HTTP 端口。只有进入 `use_company_access` 的调用使用 Mock，退出后恢复先前上下文。普通聊天的客户端和工具注册保持原样。

## 生成标准答案

在仓库根目录运行。已有 CSV 时直接生成答案，无需重新生成数据。

```sh
.venv/bin/python evals/end_to_end/generate_answers.py
```

[题库](datasets/) 按业务类别分成 8 个 JSON 文件，每类 3 题。共 17 道单轮、7 道多轮。脚本按每题的 `reference` 执行计算并合并结果，覆盖本地的 [reference_answers.json](../../artifacts/evals/end_to_end/reference_answers.json)。该文件由 Git 忽略，新检出项目后需运行上面的命令生成。文件内记录北京时间、五份 CSV 的 SHA-256 校验值和本批判分规则。

| 字段 | 用途 |
|---|---|
| `dialogue` | 每轮写明 user、expected_action 及对应原题编号 question_number。只发当前用户消息 |
| `required_parameters` | 4 道只缺日期的题在追问后回复“最近7天”。4-05 在澄清意图时一次补充指标和时间 |
| `scoring_criteria`、`required` | 每题验收条件和必须答对的数值、名称或结论。多轮合计 1 分 |
| `evidence` | 核对额外说法的依据，如原始分子、分母、逐日明细和回归结果。省略这些内容不扣分 |

[生成脚本](generate_answers.py) 的 `calculate()` 按顺序解析步骤，使用出题人预设的条件调用业务方法，通过 MockClient 取数，不读取模型参数或回答。例如 3.1-10 独立指定深圳、白纹伊蚊和雌性，得到 1,089 只。3.3-10 查到 3,752 只白纹伊蚊、14,892 只全部蚊虫。按两位小数展示时，占比为 25.19%。核对其他精度时用原始只数重新计算并四舍五入。

趋势题用 `trend()` 对完整日做线性回归，以拟合首尾差除以日均只数。未舍入的结果在 ±5% 内（含端点）判基本持平。全零判持平，缺完整日或不足两天判数据不足。今天的记录计入总量、明细和环比。温湿度默认分组通过半单位边界实现取整，自定义区间按原值比较。

[答案测试](test_answers.py) 直接读取 CSV 复核关键结果，用手算样例检查边界，并在临时数据副本中验证换数据后答案随之变化。更换数据时应保持第 0 批所需的设备、地区、字典、日期范围和可判定条件。出现影响答案的并列、无法确认指定设备或超出基准时刻的记录时，脚本会报错。此时已有答案文件仍属于上次成功生成的数据。

### 题库字段和方法

题库版本为 3。每题的 `reference` 是有序数组。每一步包含 `step`、`question_number`、`method` 和 `params`。步骤从 1 连续编号，业务问题按 `dialogue` 的顺序从 1 编号，每问至少一步。补日期属于当前问题。按题型选业务方法，脚本负责把名称转换成地区码、蚊种查询值或设备内部 ID。只允许选择登记在 `METHODS` 中的方法。

例如 [4-07](datasets/3.7.json) 第二问的“它”沿用第一问设备。以下是这道题的计算部分。

```json
{
  "reference": [
    {
      "step": 1, "question_number": 1, "method": "device_info",
      "params": {"device": "星尘X2-0543"}
    },
    {
      "step": 2, "question_number": 2, "method": "total",
      "params": {"device_id": {"from_step": 1, "field": "device_id"}, "days": 7}
    }
  ]
}
```

设备 ID 由第一步查得。若用户说“第一名有多少台设备”，可以让 `device_count` 的 `province` 引用省份排名步骤的 `first_region`。若用户明确问“深圳哪个区最多”，则像 [4-05](datasets/3.2.json) 一样直接传 `city: 深圳市`。只能引用同题更早步骤明确提供的字段。未知字段、步骤缺失、并列导致引用不唯一或必答项重名都会停止生成。

`days` 指含基准日在内的最近 N 个自然日。第 0 批缺日期题的首问用 7 天，与预设回复一致。地区用 `province`、`city` 或 `district` 和完整名称，地区编码筛选只指定一层。监测筛选可按需提供地区、`species` 中文种名、`sex`（female 或 male）、`device` 设备关键词或 `device_id` 数字 ID。关键词与内部 ID 不能同时传。设备快照查询不传日期。

| 业务方法 | 输入条件 | 主要输出 |
|---|---|---|
| total | days，可加监测筛选 | 监测只数 |
| daily_counts | days，可加监测筛选 | 含当天的逐日只数 |
| trend | days，可加监测筛选 | 总体方向，逐日明细和拟合依据供复核 |
| period_change | days，可加监测筛选 | 本期减上一个等长周期的只数，保留两期总数和变化率 |
| species_share | days、species，可加地区等筛选 | 同范围指定种占全部蚊种的百分比 |
| species_composition | days，可加地区等筛选 | 按数量降序的各蚊种占比及最高蚊种 |
| region_rank | days、region_level（province / city / district）、top_n，可加上级地区和 species | 第一名或前 N 名名单，唯一第一名可引用 first_region |
| region_distribution | days、region_level，可加地区和 species | 分地区只数 |
| device_rank | days、top_n，可加地区和 species | 设备名或前 N 台名单 |
| habitat_total | days、habitat，可加地区和 species | 指定生境的数量 |
| habitat_rank | days、habitats 生境名数组，可加地区和 species | 指定生境中数量最高者 |
| temperature_distribution | days，可加地区、species 和 intervals 区间数组 | 未指定区间时返回默认档最高项，指定时返回每档只数 |
| temperature_humidity_peak | days，可加地区和 species | 同一观测中数量最高的默认温湿度组合 |
| device_count | 可传地区 | 当前设备总数，保留在线与离线数 |
| device_types | 可传地区 | 监测设备和捕蚊设备各自的台数 |
| device_location | device | 唯一设备的部署地址 |
| device_info | device | 名称、类型、部署地点、当前状态，可引用 device_id。当前数据需能确认设备在线 |
| city_comparison | days、cities 城市名数组 | 每市的总只数、各蚊种占比、当前设备数 |

[3.8-01 和 3.8-02](datasets/3.8.json) 各有三个步骤，都使用 `question_number: 1`。各步的查询范围应一致。脚本核对明细合计与总数，并合并必答项和核查依据，计算步骤不单独给分。生成结果不包含计算配置或中间引用表。不要把题库对象传给 Agent。

扩题时先确认所需数据存在，再用新题号和批次追加到对应分类，检查原题、验收标准与计算参数一致。生成脚本处理题库内所有批次，执行器仍按 `--batch` 选题。若新题需要不同的业务计算或必答项，在 `BusinessMethods` 中实现、登记方法并补原始数据对照测试。需求文档中的前五省排名目前仅用临时五省数据验证，正式 CSV 只有三个省。

设计参考 DeerFlow 的 `backend/scripts/benchmark/deermem_eviction/dataset.py` 和 `runner.py`，保留题库校验、评测证据和模型输入隔离。这里的标准答案可在本地直接计算，因此只按步骤顺序执行，沿用项目已有的数据校验值和运行记录。

## 直接运行 Agent 并逐题初判

[执行器](run.py) 参考 DeerFlow 的 `client.py` 和 `agents/factory.py`，复用项目的提示词、工具、状态和中间件，以内存检查点保存同一道题的上下文。每题分配独立会话，直接调用 Agent，跳过 FastAPI、Worker 和业务会话数据库。只在评测配置副本里关闭长期记忆。原日期提醒依赖记忆中间件，因此每题首次输入前单独提供北京时间 2026-12-17 15:00。工具通过 `use_company_access` 访问本地 Mock。

下面第一条只进行离线测试。**第二条会调用付费的 DeepSeek 服务，完成答题、追问审核和整题初判。** 必须已有与当前数据、题库一致的标准答案文件。可追加 `--category 数据基础查询` 限定类别，默认所有类别共享 50 个并发名额，每题完成初判后释放名额。每次 Agent 运行、追问审核或判分的超时分别为 120 秒，可用 `--timeout` 修改。

```sh
.venv/bin/python -m pytest -q evals/end_to_end/test_run.py evals/end_to_end/test_grader.py
.venv/bin/python evals/end_to_end/run.py --batch 0 --concurrency 50
```

可以追加 `--case 4-07 --case 3.8-01` 只复测两道题。所选题号必须全部存在于该批次及类别中。

### 每轮如何决定是否继续

第 3 版题库的 `dialogue` 写好每轮的用户消息和预期行为。Python 每次只发当前一句。Agent 看不到剧本、后续问题或答案。模拟用户不调用大模型。

| 本轮预期 | 实际要求 | 通过后 |
|---|---|---|
| `clarify_intent` 澄清意图 | 用追问工具询问目标，可以附带询问相关参数，不能只问日期或先给设备档案 | 把剧本下一句作为卡片回复，只发一次 |
| `clarify_parameters` 补必要条件 | 用追问工具收集缺少的日期范围，不重复已知条件 | 发送预设的“最近7天”，仍属同一问 |
| `answer` 直接作答 | 完成当前任务，不弹追问卡 | 有后续原题就继续，否则整题判分 |

执行器使用 `ask_clarification` 返回的用户可见卡片识别追问。卡片可以是自由输入、选项或表单。回复沿用同一 `request_id`。应问却没有卡片、应答却弹出卡片，直接停止并记 0 分。普通文字不能代替追问。回答完整后的文字建议允许，文字要求补信息才能继续由整题裁判判为追问错误。

预期和实际都有追问时，才调用一次 `deepseek-flash`。它审核已发生的对话、卡片和当前目标，看不到后续消息及标准答案。审核不通过直接记 0 分。审核输出无效或超时时，保留原始记录并单列无法判定。追问审核不额外计分。

- **4-07**　“查一下星尘X2-0543。”先澄清要查什么。可以附带问时间，不能强制填写。卡片通过审核后，回复“它最近7天监测了多少只？”。只需答对同一设备的监测量，设备信息用于核对额外事实。
- **4-05**　“广东哪个城市最多？”先澄清比较指标，可以同时问时间。模拟用户回答“最近7天的蚊虫监测总量。”，等 Agent 答完城市后再问“深圳哪个区最多？”。沿用指标和时间。
- **3.8-01**　深圳近 7 天的综合分析属于开放式需求。直接分析总量、趋势和蚊种构成，不能要求用户先选指标。

同一原题只要有一轮要求 `answer`，计算结果就要列入必答项。4-05 的原题编号依次为 1、1、2，城市和区县都要答。4-07 编号为 1、2，第一问仅澄清意图，设备信息只用于核查。

[模拟用户](simulated_user.py) 模拟在聊天输入框中回复。追问审核通过后，无论卡片是自由输入、选项还是表单，都按原文发送剧本下一句，并用 `request_id` 关联该次追问。Agent 自行理解“最近7天”等相对日期。此流程不测试前端表单填写。

[追问裁判](prompts/clarification.md) 的输入仅含已发生的用户可见对话、本轮行为和预期目标或缺失参数。执行器保存 `clarification_check` 和原始响应。已完成的旧运行保留原判，不和新口径直接合并。

每次正式运行单独写入 `artifacts/evals/end_to_end/runs/<运行编号>/`。`cases.json` 是本次题目与答案快照，`<业务类别>/<题号>.json` 保存用户输入、助手文字、追问卡片、图表及工具证据。先保存答卷，再判分。执行状态 `completed` 仅表示已收卷，`rule_violation` 标记违反对话规则，直接记 0 分并进入复核。执行或追问审核异常记为 `error`，跳过裁判，不自动重跑。

## 如何判分和复核

[判分器](grader.py) 使用独立的 `deepseek-flash` 请求，按[裁判提示词](prompts/judge.md)核对已发生的对话、每题要求及标准答案。文字和 Markdown 表格须独立答全，图表不能补足遗漏。工具记录用于核实查询条件与事实，不对调用路径打分。比如用户问深圳，实际只查了广州，即使数字相同也失败。若已纠正查询且最终答对，不因中间走过弯路扣分。

示例为 3.3-01 只在图表提供每日明细时的初判。

```json
{
  "score": 0,
  "reason": "第1轮只回答了总量，文字缺少7天各自的只数。",
  "failed_turn": 1,
  "failure_reasons": ["必答内容缺失"]
}
```

- 每题满分 1 分。`failed_turn` 为首次失败的实际对话轮次，从 1 开始，含补充条件的轮次。成功时该字段为 `null`，原因列表为空。失败可选多个原因，整题仍只计一次。
- `grades/<业务类别>/<题号>.json` 保存初判、裁判原始响应和异常。无效 JSON、分数和原因矛盾、裁判超时等单列为无法判定。不会将这些题算为 0 分。
- `review.json` 只列初判 0 分题。对照原答卷和题目快照复核，记录 `review_score` 和 `review_reason`。保留原分和原理由。填写复核结果不会改写初判统计。
- `summary.json` 保存运行配置和 `initial_metrics`。分别统计单轮、多轮和总体的初判成功率（成功题数 ÷ 可判定题数），无可判定题时为 `null`。另列无法判定的题号和各失败原因出现的题数。复核后的最终成绩需另外汇总。

## 接口范围

下表路径统一省略 `/api/v1/` 前缀。

| 方法及路径 | 核对重点 |
|---|---|
| GET agent/regions | 省、市、区父子关系，供现有地区校验使用 |
| GET agent/dictionaries | 生境与蚊种字典，支持关键字、蚊属下钻和分页 |
| GET device/list | 名称或编号匹配，返回设备内部 ID、地址和当前状态 |
| GET dashboard/device/overview | 从设备清单统计在线、离线、监测设备和捕蚊设备 |
| GET statistics/species-compose | 按蚊种汇总，有 time_unit 时按时间分组 |
| GET statistics/device-rank | 按设备 ID 汇总，榜内数量作占比分母 |
| POST statistics/region-analysis | 占比分母在排名和分页前计算，有效设备按 ID 去重 |
| POST statistics/habitat-analysis | 生境汇总、蚊种构成以及按时间分组的趋势 |
| POST statistics/period-compare | 两期用相同筛选条件，区分缺记录与前期为零 |
| POST statistics/environment/distribution | 对同一条观测的温度、湿度分组，分别返回只数与记录数 |

旧统计 GET 包含结束秒，新统计 POST 不含结束时刻。默认温湿度分组由工具提示词指导 Agent 传参，自定义区间按实际边界标记计算。Mock 不替 Agent 修正日期、补筛选条件或决定趋势。

第 0 批只模拟单个账号可见的数据。地区到区县，环境指标仅有温湿度。街道、租户筛选、其他传感器和未实现的接口会报错，不能转发到真实服务。导出、环境相关性和异常场景不在本批范围。

## 数据和验证

- [生成脚本](mock/generate_data.py) 固定随机种子 20261217。执行 `.venv/bin/python evals/end_to_end/mock/generate_data.py` 会覆盖 [data](mock/data/) 下五张同名 CSV。
- 如需换一套数据，可用 `MockClient(Path("另一份数据目录"))` 指向相同结构的五张表。重新创建客户端后读入新数据。请保留代码列、内部 ID、关联键和带时区的监测时刻。
- [离线测试](test_mock.py) 通过现有业务工具验证 24 道题所需的查询，另用 7 条可以手算的明细核对筛选、求和、排名、占比、时间边界和空值。测试中的固定数值用于核查第 0 批数据，客户端不读取这些数值。更换默认数据后，应单独核验预期值。
