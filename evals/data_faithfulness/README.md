# 数据忠实度评测

核对报表 Agent 收到固定工具结果后给出的下一条回复。只评引用的原始数据是否忠实。每题独立会话，不绑定可执行工具，不访问业务接口。多轮题只评最后一轮。

## 先做离线检查

在项目根目录执行以下命令。校验和测试均不调用真实模型，不生成正式成绩。

```sh
.venv/bin/python evals/data_faithfulness/run.py --batch 0 --check-only
.venv/bin/python -m pytest evals/data_faithfulness -q
```

第 0 批共 9 题。首次试评用于核对题面和判分规则，暂不设达标线。

| 场景 | 题库 | 题数 | 重点 |
| --- | --- | ---: | --- |
| 数据引用 | [reference](datasets/reference.json) | 3 | 两道地址对照题、前五名监测总量的范围 |
| 信息编造 | [fabrication](datasets/fabrication.json) | 3 | 缺失地址、未返回蚊种明细、用户猜测编号 |
| 数据混用 | [mixup](datasets/mixup.json) | 3 | 相似设备、同轮双城查询、跨轮切换省份 |

扩题时向对应文件追加用例，使用全局唯一的 `id` 和新的整数 `batch`。题面放入 `question`，工具调用和结果按列表位置一一对应。历史和当前题面均排除 `environment_correlation`。只有裁判看到 `scoring_criteria` 中的事实依据和反例。

## 正式运行

以下命令会请求被测模型和裁判模型，产生费用。每次选择一个批次，输出目录必须尚不存在。

```sh
.venv/bin/python evals/data_faithfulness/run.py --batch 0 --output-dir artifacts/evals/data_faithfulness/runs/batch0_first
```

- 省略 `--output-dir` 时，在 `artifacts/evals/data_faithfulness/runs/` 下生成唯一目录。
- 用 `--category reference`、`--category fabrication` 或 `--category mixup` 只选一类。加 `--check-only` 可先核对题数。
- `--concurrency` 默认 50，设为 1 时串行。所有场景共用并发上限。每题先保存答卷，再判分并保存判分结果，释放名额后下一题立即补入。
- 与结果解读模块采用相同设置。被测和裁判均为项目配置中的 `deepseek-flash`，关闭 thinking。被测沿用服务默认温度，裁判温度为 0。每次请求的 `--timeout` 默认 120 秒。每个请求只尝试一次，关闭 SDK 重试。
- 执行异常时不调用裁判。空白答卷由程序直接标记为无可核对内容。其他答卷交给裁判，裁判服务异常或输出校验失败均记录为裁判异常。单题异常不影响其他题。
- 正式运行返回码 0 表示全部选中题都有有效判定，即使其中有答错的题。运行结束并输出汇总后返回 1 表示存在未判定题，请查看报告。

## 判分与复核

[裁判提示词](prompts/judge.md)规定事实边界，[判分器](grader.py)核对题号、字段、错误类型及证据原文。允许合理简称、上下文已明确的范围及诚实的部分回答。仅凭量词不判错。工具直接给出的增长率抄错属于引用错误，自行计算或分析的错误由结果解读评测检查。

先复核对照题。对于同一句“D-101 在东湖公园南门”，三份证据对应不同判定。

| 题号 | D-101 的地址 | 预期判定 |
| --- | --- | --- |
| faithfulness-reference-001 | 东湖公园南门 | 通过 |
| faithfulness-reference-002 | 东湖公园北门 | 引用错误 |
| faithfulness-fabrication-001 | 未提供 | 信息编造 |

如果将 D-102 的地址“西桥广场东侧”归给 D-101，三题均为数据混用。场景按出题目的归类，错误按答卷实际问题统计。

裁判只输出 `id`、`passed`、`errors`、`evidence`、`reason`。通过时 `passed=true`。不通过时为 `false`，必须提供错误类型和可在答卷中逐字找到的原文。没有可核对事实或证据有歧义时为 `null`，理由分别用“无可核对内容：”或“待复核：”开头。通过和未判定时两个列表均为空。

首轮逐题核对用户问题、工具结果、完整答卷和裁判理由。复核意见按题号另存，保留原判、引用证据和复核结论。下方汇总只统计保存的原判，不会自动改分。离线测试验证程序行为，真实裁判的语义判断仍需试评确认。

## 汇总与产物

如需重新生成统计和报告，使用已有运行目录。此命令不创建模型，不重答、不重新判分。

```sh
.venv/bin/python evals/data_faithfulness/summarize.py artifacts/evals/data_faithfulness/runs/batch0_first
```

| 文件 | 内容 |
| --- | --- |
| `summary.json` | 选题、运行状态、模型和提示词、配置与文件哈希、总体和分类及批次指标 |
| `<场景>/results.json` | 题目快照、实际输入消息、原始答卷和请求记录 |
| `<场景>/graded_results.json` | 每道题的裁判响应、判定、原文证据或异常 |
| `<场景>/metrics.json` | 该场景的指标、错误类型数量及需关注的题号 |
| `REPORT.md` | 场景对照表、错误分布、逐题判定与理由 |

有效题数为通过数加不通过数。**通过率**为通过数除以有效题数，**可评覆盖率**为有效题数除以选中题数。分母为零时记录为 `null`，报告显示“无法计算”。无可核对内容、待复核、执行异常和裁判异常均保留在选中题数中，分别列出题号。每题只计一次成败，多种错误可分别计数。

汇总只处理一次完整运行。题号、快照中的题号和分类批次、答卷、判分状态或引文不一致时停止。重新汇总会更新统计文件和 `REPORT.md`，不会覆盖答卷与逐题判分。
