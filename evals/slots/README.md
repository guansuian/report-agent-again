# 槽位填充与条件继承评测

只维护一套正式用例，按五类分文件。每题用 `id` 标识，用 `batch` 记录加入批次；每次选择要测的类别和批次，结果独立保存。累计汇总只读取已有成绩，不重新调用模型。

## 用例目录与批次

```text
evals/slots/
├── datasets/
│   ├── basic_extraction_cases.json
│   ├── boundary_cases.json
│   ├── clarification_cases.json
│   ├── completion_cases.json
│   └── context_update_cases.json
└── examples/
    └── sample_cases.json       # 格式示例，不参与正式运行
```

| 类别 | 参数名称 | 当前题数 |
| --- | --- | ---: |
| 基础参数提取 | `basic_extraction_cases` | 19 |
| 参数边界 | `boundary_cases` | 21 |
| 追问参数合理性 | `clarification_cases` | 36 |
| 追问后的参数补充 | `completion_cases` | 39 |
| 多轮条件更新 | `context_update_cases` | 33 |
| 合计 | | 148 |

批次 0 包含最初的 68 题；批次 1～8 各新增 10 题。批次是跨五类的统一编号，同一批可以包含不同类别的题。后续扩题直接在对应分类文件追加题目、分配新的批次，不再复制整个目录。

每题的结构如下（省略了具体步骤）：

```json
{
  "id": "slots-basic-date-range-001",
  "category": "基础参数提取-时间与粒度",
  "batch": 0,
  "steps": []
}
```

正式用例的 `steps` 必须非空，包含用户输入、期望参数或追问要求；多轮题继续使用预置回答与固定工具结果。ID 在五类中不能重复，批次必须为非负整数。

## 当前数值区间规则（V4 新口径）

温度、湿度等数值范围只给一侧边界时，另一侧按 `null` 表示无界，不为此追问，也不自行补成0或100。例如：

| 用户条件 | 预期行为 |
| --- | --- |
| 湿度最低40%，日期等必要条件已齐全 | 直接查询，`lower=40, upper=null` |
| 湿度最高到80%，不包括80%，其余条件已齐全 | 直接查询，`lower=null, upper=80, upper_inclusive=false` |
| 从11月1日起，湿度最低40%，未给结束日期 | 只追问结束日期，不追问湿度上限 |
| 要一个湿度区间，但没有给任何边界 | 追问区间范围 |
| 两段区间按现有条件会重叠 | 追问冲突的区间条件，不自行接到上一段边界 |
| 用户明确要换一个边界值，但没有给新值 | 追问新值；不等同于取消该侧限制 |

该规则适用于环境分布的 `axes`、相关性的 `sensor_range` 和查询筛选的 `environment_filters`。仍沿用当前对话已明确的条件；用户修改哪一项，就更新哪一项。日期缺项仍按原要求追问，不把数值范围规则推广为日期无界。

“追问参数合理性”同时检验该问和不该问的情况。原先专门要求补另一侧边界的8道多轮补充题，改为补日期等真实缺项；部分回答同时主动增加边界，用于检查条件保留和更新。下表记录输入或预期发生变化的18题，ID、分类文件、批次及步骤数保持不变，总范围仍为148题、234步。

| 用例 ID | 本次调整 |
| --- | --- |
| `slots-clarify-r03-humidity-upper-001` | 单侧湿度范围直接查询，上限为null |
| `slots-clarify-r04-humidity-lower-001` | 单侧湿度范围直接查询，下限为null |
| `slots-clarify-r05-temperature-lower-001` | 单侧温度范围直接查询，下限为null |
| `slots-clarify-r05-humidity-upper-001` | 单侧湿度范围直接查询，上限为null |
| `slots-clarify-r05-correlation-lower-001` | 单侧相关性均值范围直接查询，下限为null |
| `slots-clarify-r06-joint-missing-lower-001` | 联合分布直接查询，湿度下限为null |
| `slots-clarify-r06-temperature-upper-001` | 保留负温度下限，上限为null |
| `slots-clarify-r08-joint-missing-upper-001` | 联合分布直接查询，湿度上限为null |
| `slots-clarify-r08-date-and-humidity-upper-001` | 只追问结束日期 |
| `slots-clarify-r08-filter-lower-001` | 地区查询直接采用单侧温度筛选 |
| `slots-complete-r04-humidity-lower-001` | 改为补日期，保留无下限湿度范围 |
| `slots-complete-r04-upper-inclusion-001` | 改为补日期，回答时主动增加含上限的温度条件 |
| `slots-complete-r05-temperature-negative-lower-001` | 改为补日期，回答时主动增加负下限 |
| `slots-complete-r05-humidity-upper-001` | 改为补日期，回答时主动增加湿度上限 |
| `slots-complete-r05-correlation-zero-lower-001` | 改为补日期，回答时主动增加零下限 |
| `slots-complete-r06-joint-missing-lower-001` | 改为补日期，保留湿度下限null及原温度分段 |
| `slots-complete-r08-filter-lower-001` | 改为补日期，保留单侧温度筛选、排名和分页 |
| `slots-complete-r08-partial-date-and-upper-001` | 改为分两轮补日期，湿度上限保持null |

另外清除了追问、补充和多轮更新三类共48题备注中的旧规则；未定义区间、区间重叠和明确更换边界的预期追问保留。评分器及追问判分提示词仍按用例中的 `required_slots`、`forbidden_slots` 和工具参数检查，不新增自动兼容或重判逻辑。

V0～V3 的运行快照、成绩和汇报页面保留原口径，不按新规则回写。新运行使用V4等明确标签；题目内容和评分预期已经变化，不能将标准放宽后的涨分直接解释为模型能力提高，也不能仅凭相同ID复用旧分数。JSON中的 `version=1` 仍表示文件格式，不是评估口径版本。

## 选择要运行的题

以下命令都在项目根目录执行。真实执行会产生被测模型和追问判分模型的调用费用；汇总和离线测试不会。

被测模型与判分模型使用现有 `config.yaml` 配置，不新增模型配置文件。包含追问时必须指定 `--judge-model`，不会自动选择判分模型。

先运行批次 0 的 68 题：

```bash
.venv/bin/python evals/slots/run.py \
  --version slots-v4 \
  --model deepseek-flash \
  --judge-model deepseek-flash \
  --batches 0 \
  --output-dir artifacts/evals/slots/runs/run_001
```

再只运行批次 1 新增的 10 题：

```bash
.venv/bin/python evals/slots/run.py \
  --version slots-v4 \
  --model deepseek-flash \
  --judge-model deepseek-flash \
  --batches 1 \
  --output-dir artifacts/evals/slots/runs/run_002
```

其他选择方式：

| 需要运行什么 | 参数 |
| --- | --- |
| 全部五类、全部批次 | 不填写 `--layers` 和 `--batches` |
| 批次 0～2，共 88 题 | `--batches 0 1 2` |
| 两个类别的批次 3 | `--layers clarification_cases completion_cases --batches 3` |
| 一道题 | `--case-id slots-basic-date-range-001` |

类别、批次、单题 ID 同时指定时取交集；不存在的批次、重复 ID 和空选择会在模型调用前报错。某类在选中批次没有题目时，不为该类创建结果目录。

`--version` 是本次运行的人工标签。`--timeout` 默认每步 120 秒，包含判分和固定结果后的续跑。`--output-dir` 必须是新目录，已有目录会报错；省略时在 `artifacts/evals/slots/runs/` 下自动生成包含版本、模型、UTC 时间和短编号的目录名。

## 每次运行的产物

```text
artifacts/evals/slots/
├── runs/
│   ├── run_001/
│   │   ├── summary.json
│   │   ├── basic_extraction_cases/
│   │   │   ├── results.json
│   │   │   ├── graded_results.json
│   │   │   └── metrics.json
│   │   └── …其他参评类别/
│   └── run_002/
│       ├── summary.json
│       └── …本次参评类别/
└── summaries/
    └── summary_001/
        ├── sources.json
        └── metrics.json
```

| 文件 | 内容 |
| --- | --- |
| 运行根目录 `summary.json` | 运行状态、选择范围、选中的 ID、题库目录快照、执行条件，以及总体、分类、批次和累计指标 |
| 分类目录 `results.json` | 本次实际使用的完整用例快照、每步输入、模型请求与原始输出、调用参数、耗时和异常 |
| 分类目录 `graded_results.json` | 每题 ID、批次、得分、每步结论及原因；追问判分模型和实际判分提示词 |
| 分类目录 `metrics.json` | 该类总体、业务子类、批次成绩，以及失败和无法评估的题目清单 |

运行根目录的 `catalog` 记录五类题库中每题的 ID、分类、批次和内容摘要值；实际参评题的全文保存在对应分类的 `results.json`。`evaluation` 保存模型配置（不包含密钥）、运行配置及执行代码/提示词的摘要值。摘要值用于判断两次运行是否使用相同内容，不是模型评分。

运行状态 `completed` 表示所有选中题目已完成本次执行流程，不表示全部通过；逐题超时仍可能记录为 `not_evaluable`。被取消或外部异常中断的运行标记为 `interrupted`，保留已写入的证据，不能作为完整运行合并。

现有前端已支持的类别仍可导入：选择直接包含三份 JSON 的**分类子目录**。本次没有新增前端批次选择或合并汇总页面。

## 合并不同运行的成绩

明确指定要合并的运行目录：

```bash
.venv/bin/python evals/slots/summarize.py merge \
  artifacts/evals/slots/runs/run_001 \
  artifacts/evals/slots/runs/run_002 \
  --output-dir artifacts/evals/slots/summaries/summary_001
```

这会把 68 题和新增的 10 题合成 78 题成绩。不会再次调用模型，不修改原运行，也不复制整套原始回答。

- `sources.json`：每题采用哪个运行、哪个原始文件和判分文件；路径相对于汇总目录，输入文件摘要值用于复核。保留原运行目录，才能追溯证据。
- `metrics.json`：总体、分类、单批次与累计批次成绩。
- 汇总目录必须不存在；省略 `--output-dir` 时，在 `summaries/` 下生成新目录。
- 仅接受新流程生成的完整运行。旧九轮历史产物仍保留查看，不做自动转换。
- 模型、配置、提示词或执行/判分代码不一致时拒绝合并。同一 ID 的题目内容、类别或批次变了，也拒绝混用；新增 ID 的新批次可以合并。

### 重复题必须明确选择

如果一次跑批次 0，另一次又跑批次 0～1，批次 0 会重复。即使两次都通过，程序也会报出重复 ID 和候选目录，不自动选最新或最高分。

创建一个选择文件，例如 `/tmp/slot_choices.json`：

```json
{
  "slots-basic-date-range-001": "artifacts/evals/slots/runs/run_003"
}
```

实际使用时，要列出报错中的**全部重复 ID**，分别指定采用哪个输入运行。路径按执行命令时的工作目录解析。然后在合并命令末尾增加：

```bash
--choices /tmp/slot_choices.json
```

选择文件只能指定本次重复的题；指定的运行必须真的包含该题。原始成绩始终分别保留。

### 累计范围不完整时

只跑批次 1 时，本次成绩是 10 题。累计到批次 1 本应覆盖 78 题，但缺少批次 0 的 68 题，不能把 10 题的表现说成 78 题的成绩。

因此 `by_batch` 和 `cumulative` 同时保存：

| 字段 | 含义 |
| --- | --- |
| `total_cases` | 本次汇总实际选用了多少题的结果 |
| `expected_cases` | 在所选类别范围内，该批次或累计范围应该有多少题 |
| `complete` | 这些题的记录是否齐全；不表示全部通过或全部可评 |
| `missing_case_ids` | 尚缺哪些题的记录 |

`overall` 只统计明确选中的结果。累计曲线应标为“按批次累计成绩”，不是多轮独立评估；存在缺题时必须展示缺题情况。

## 评分规则保持不变

执行器在业务工具执行前暂停；工具名称、次数、参数格式和业务参数由代码检查，追问内容由判分模型检查。业务查询使用预置结果，不访问真实公司接口。

多轮题按真实对话顺序运行。每步通过得 1 分，失败得 0 分；前一步失败后停止本题，后续步骤不再得分，整题满分不变。例如两步题可得 0/2、1/2 或 2/2。

整题全部步骤通过才算通过。无法完成判分时记为 `not_evaluable`，整题分数为 `null`，证据保留，不自动重试。

- 步骤得分率 = 可评题实际得分之和 / 可评题满分之和。
- 可评覆盖率 =（通过题数 + 失败题数）/ 实际纳入汇总的题数。

地区参数仍逐字段比较；本次只调整批次流程，没有改变省略上级地区的判分标准。

## 重算汇总与按需重判

只重算一次运行的汇总，不调用模型：

```bash
.venv/bin/python evals/slots/summarize.py run artifacts/evals/slots/runs/run_001
```

只重算一个类别的指标：

```bash
.venv/bin/python evals/slots/summarize.py category \
  artifacts/evals/slots/runs/run_001/basic_extraction_cases/graded_results.json
```

确需重判时仍可运行：

```bash
.venv/bin/python evals/slots/grader.py \
  artifacts/evals/slots/runs/run_001/clarification_cases/results.json \
  --judge-model deepseek-flash
```

重判会覆盖该类 `graded_results.json`，追问会调用判分模型；不重跑被测模型，也不能补出未执行步骤。之后重算分类及运行汇总。若判分模型或提示词已改变，程序会拒绝把新判分混入原运行口径；不要手工改元数据绕过检查，应在统一条件下重新评估。

已生成的跨运行汇总不会跟随源文件自动更新。重判后应重新生成新的合并汇总，旧 `sources.json` 中的文件摘要可用于识别来源发生了变化。

## 离线验证

```bash
.venv/bin/python -m pytest evals/slots -q
```

使用假模型验证多轮执行、批次与类别筛选、累计缺题提示、重复题选择、来源追踪和不同条件拒绝合并。不会访问真实模型或公司接口。
