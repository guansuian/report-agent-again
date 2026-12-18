# 结果解读评估

检查模型拿到工具结果后，能否给出完整、正确且有证据支持的结论。每道题使用独立会话，固定工具返回，不访问业务接口，也不允许模型继续查数。

## 题库与成绩

批次 0 至 7 共 96 题，每批新增 12 题，每类各 3 题。每个分类文件按 `batch` 追加，保留原题号。模拟数据经项目真实工具函数转换为模型可见的结果。

[累计报告](../../artifacts/evals/result_interpretation/summaries/batch0-7_20261214/REPORT.md) · [题目与预期结论](../../artifacts/evals/result_interpretation/summaries/batch0-7_20261214/题目与预期.md) · [首批报告](../../artifacts/evals/result_interpretation/summaries/batch0_20261214/REPORT.md)

| 类别 | 题库 | 重点 |
| --- | --- | --- |
| 趋势判断 | [trend](datasets/trend.json) | 持平、转折、增速、缺失日期与零值 |
| 排名比较 | [ranking](datasets/ranking.json) | 并列、分页、相邻日增量和不完整的日期 |
| 占比解读 | [share](datasets/share.json) | 筛选范围、分母、百分点和取整误差 |
| 综合分析 | [synthesis](datasets/synthesis.json) | 增量与增幅、不同周期、合计与设备平均量 |

本轮从 60 题起，每批结束后检查是否提前停止。要求累计正确率至少 90%，各类至少 85%，可评覆盖率 100%，连续 3 批没有新错误类型，且判分争议全部解决。达到 96 题停止。各批只执行新增题，累计成绩沿用旧答卷和原判。以上条件只用于本轮扩题。

## 如何运行

在项目根目录先做离线检查。以下命令不会调用模型。

```sh
.venv/bin/python evals/result_interpretation/run.py --batch 0 --check-only
.venv/bin/python -m pytest evals/result_interpretation -q
```

以下命令会调用真实模型，产生费用。每次运行创建独立目录，重新执行会生成新答卷。

```sh
.venv/bin/python evals/result_interpretation/run.py --batch 0 --concurrency 50
```

可用 `--category trend` 只测趋势判断。并发上限默认为 50，所有类别共用。每道题保存答卷后立即判分，结束后空出的名额由下一题接替。设为 1 时串行运行。

被测和裁判均使用 deepseek-flash，关闭深度思考。被测使用当前工作区生产提示词和服务默认温度，裁判使用[判分说明](prompts/judge.md)，温度为 0。每次请求默认超时 120 秒，每题各请求一次，执行失败时跳过判分。异常单独记录，不自动重试或改判。

## 如何查看结果

在 `artifacts/evals/result_interpretation/runs/` 下找到本次目录。先看 `summary.json` 的总体、分类、批次成绩和运行条件。每个分类目录下，`results.json` 保存题目快照、模型输入和答卷，`graded_results.json` 保存裁判输出与理由，`metrics.json` 保存分类成绩。用题号对应三者。

- 正确率为通过题数除以有效题数。覆盖率为有效题数除以选中题数。分母为零时记录 null。
- 原判按题计一次成败，同题可有多种错误。空白答卷算失败。请求失败、裁判输出无效单列。题面数据缺失仍可正常判分。
- 首轮逐题复核，另存复核意见和报告。保留裁判原判，争议题单列，未解决的争议不计入复核后的有效题数。首批仅检查评测方案，不设上线门槛。

用下列命令从已保存的原判重新统计。它不调用模型，也不把复核意见写回原判。

```sh
.venv/bin/python evals/result_interpretation/summarize.py <运行目录>
```
