# 意图与行动决策评测操作教程

按 **执行 → 判分 → 汇总 → 展示** 的顺序操作。以下命令都在项目根目录执行，以“易混淆意图对照”为例。

运行前确认 `.venv` 已安装项目依赖，并已在 `backend/packages/harness/config.yaml` 和对应 `.env` 中配置模型地址与 API Key。只有执行器会调用真实模型并产生费用；判分、汇总不调用模型。

| 环节 | 执行什么 | 读取什么 | 执行后新增的产物 |
| --- | --- | --- | --- |
| 执行 | `run.py` | 用例集 JSON | `results.json`：记录模型实际做了什么 |
| 判分 | `grader.py` | `results.json` | `graded_results.json`：记录每题是否通过及原因 |
| 汇总 | `summarize.py` | `graded_results.json` | `metrics.json`：记录整体数量、准确率和覆盖率 |
| 展示 | 前端评测中心 | 同一次运行的三个 JSON 文件 | 可视化页面，不生成新的评测文件 |

## 一次运行四类评测

在项目根目录执行：

```bash
./evals/intent/run_all.sh --version v1
```

指定模型时使用配置中的模型名：

```bash
./evals/intent/run_all.sh --version v1 --model deepseek-flash
```

脚本按基础工具覆盖、易混淆意图对照、行动决策、多轮意图的顺序，为每类执行 `run.py → grader.py → summarize.py`。四类共用指定版本和模型；不传 `--model` 时使用配置中的第一个模型。

**产物：** 每类各生成一个新运行文件夹，包含 `results.json`、`graded_results.json`、`metrics.json`，共四个文件夹。文件夹位于各自的分类目录，运行名称相同，如 `v1_deepseek-flash_20261130T023654Z-a3ff2ac1`。全部完成后，终端会列出四个目录，按第 4 步分别导入前端查看。

某一步执行报错时立即停止，提示失败的用例集、步骤及结果目录，保留已有文件；不会自动重试、继续后续步骤或建立 baseline。某题被判为 `fail` 或 `not_evaluable` 是评测结果，不等于脚本报错，不会因此停止；模型请求失败导致执行器返回非零退出码时会停止。重新执行总脚本会新建另一批运行目录。

只需要运行某一类或单独判分、汇总时，使用下面的分步命令。

## 第 1 步：执行用例，生成 results.json

```bash
EVAL_DATASET="contrast_cases"
EVAL_VERSION="v1"
.venv/bin/python evals/intent/run.py --dataset "evals/intent/datasets/$EVAL_DATASET.json" --version "$EVAL_VERSION"
```

`--version` 必填，由你手动指定，如 `v1`、`v2`；版本名不能为空或包含路径分隔符 `/`、`\`。模型名自动读取实际使用的模型；不传 `--model` 时使用配置中的第一个模型。

按要运行的评测项目设置 `EVAL_DATASET`。四类用例共用执行、判分和汇总脚本：

| 评测项目（前端选项） | EVAL_DATASET | 用例数 |
| --- | --- | --- |
| 基础工具覆盖 | `base_cases` | 14 |
| 易混淆意图对照 | `contrast_cases` | 8 |
| 行动决策 | `action_cases` | 6 |
| 多轮意图 | `context_cases` | 12 |

例如运行多轮意图时，先设置 `EVAL_DATASET="context_cases"`，再执行上面的 `run.py` 命令。每题的 `history` 是固定前序对话，`input` 是当前用户输入；只实际运行并评判最后一轮，不重新执行历史查询，不检查日期、地区等参数是否正确继承。

**本步产物：** 新建一次运行文件夹，并在其中生成 `results.json`：

```text
artifacts/evals/intent/contrast_cases/v1_deepseek-flash_20261130T023654Z-a3ff2ac1/results.json
```

运行文件夹按 `<版本>_<模型名>_<UTC时间>-<短编号>` 命名，上面的名称仅为示例；时间和短编号用于区分同版本、同模型的多次运行。已有目录不改名。指定 `--output-dir` 时直接使用指定目录，不自动添加上述名称。

分类目录与 `EVAL_DATASET` 一致，多轮意图的结果会保存在 `artifacts/evals/intent/context_cases/<本次运行文件夹名>/results.json`。

这个文件保存问题、期望行动、实际行动、工具名称与参数、模型请求与输出，以及错误和耗时。下面是一条用例的部分字段示例：

```json
{
  "id": "contrast-species-compose-001",
  "input": "请查询2026年11月1日至11月7日广东省整段时间的蚊虫监测总量，地区内全部设备、全部蚊种、全部性别，包含首尾全天。",
  "status": "completed",
  "actual": {
    "action": "tool",
    "tool_calls": [{"name": "species_compose"}]
  }
}
```

完整文件是包含 `dataset`、`results` 等内容的对象；上面的示例只展示 `results` 中一条记录的部分内容。`completed` 表示完成采集，**不代表评测通过**。执行器停在业务工具执行前，不实际查询业务数据。

**下一步：** 使用终端打印的结果路径，找到本次 `results.json`，交给判分器。

## 第 2 步：判分，生成 graded_results.json

把下面的 `<本次运行文件夹名>` 替换为第 1 步实际生成的完整文件夹名（包括版本、模型名、时间和短编号），在同一个终端继续执行：

```bash
EVAL_RUN_DIR="artifacts/evals/intent/$EVAL_DATASET/<本次运行文件夹名>"
.venv/bin/python evals/intent/grader.py "$EVAL_RUN_DIR/results.json"
```

**本步产物：** 在同一个运行文件夹内生成 `graded_results.json`；已有同名判分文件时直接覆盖，原来的 `results.json` 保留不变。

这个文件是判分记录列表，每条记录包含用例 ID、判分、期望行动、实际行动、实际工具和理由。例如：

```json
[
  {
    "id": "contrast-species-compose-001",
    "verdict": "pass",
    "expected_action": "tool",
    "actual_action": "tool",
    "actual_tools": ["species_compose"],
    "reasons": ["行动及工具选择符合期望。"]
  }
]
```

`verdict` 有三种：`pass`（通过）、`fail`（未通过）、`not_evaluable`（无法判定，可能需要检查执行错误或人工审核）。

**下一步：** 将本次 `graded_results.json` 交给汇总脚本。

## 第 3 步：汇总，生成 metrics.json

在同一个终端继续执行，沿用上一步的 `EVAL_RUN_DIR`：

```bash
.venv/bin/python evals/intent/summarize.py "$EVAL_RUN_DIR/graded_results.json"
```

**本步产物：** 在同一个运行文件夹内生成 `metrics.json`；已有同名指标文件时直接覆盖，前两个文件保留不变。

这个文件保存整体指标和需要继续处理的用例清单。例如，8 条对照用例全部通过时：

```json
{
  "total_cases": 8,
  "passed": 8,
  "failed": 0,
  "not_evaluable": 0,
  "accuracy_percent": 100.0,
  "evaluable_coverage_percent": 100.0,
  "failed_cases": [],
  "not_evaluable_cases": []
}
```

- 准确率：通过数 ÷（通过数 + 未通过数）× 100%。
- 可判定覆盖率：（通过数 + 未通过数）÷ 总用例数 × 100%。
- `failed_cases` 保存未通过用例，`not_evaluable_cases` 保存无法判定用例，均包含判分理由。

无法判定的用例不计入准确率分母，但会降低可判定覆盖率。分母为 0 时，对应比率为 `null`，表示无法计算。

**下一步：** 确认本次运行文件夹已有三个文件，再交给前端：

```text
<本次运行文件夹名>/
├── results.json          # 执行器产物：实际行动和执行记录
├── graded_results.json   # 判分器产物：每题判分及理由
└── metrics.json          # 汇总产物：整体指标及待处理清单
```

## 第 4 步：导入前端，展示三个产物

已有页面服务时直接打开；尚未启动时，在项目根目录运行：

```bash
./scripts/start-backend.sh
```

默认打开 http://127.0.0.1:8000，登录后进入顶部“评测中心”。修改过前端但尚未构建时，先运行 `./scripts/build-frontend.sh`；开发模式启动方式见[前端说明](../../frontend/README.md)。

1. 选择与本次用例集对应的评测项目：基础工具覆盖、易混淆意图对照、行动决策或多轮意图，名称对应第 1 步表格。
2. 点击“选择文件夹”，选择直接包含三个 JSON 文件的 `<本次运行文件夹名>` 文件夹，不要选择外层分类目录。
3. 查看指标，点击用例展开问题、期望与实际行动、判分原因、工具参数，以及原始模型请求与输出。多轮用例会先展示固定前序对话，再展示当前用户输入，判分只针对当前输入。

**本步产物：** 浏览器中的评测结果页面。页面只读取已有文件，不生成第四个评测 JSON，也不重新执行或判分；文件只在本地读取，刷新后需要重新选择文件夹。

已有完整三个文件时，可直接从第 4 步开始。模型请求失败但已生成 `results.json` 时，仍可判分和汇总，失败用例会记为“无法判定”。重复运行判分器会覆盖判分文件；重复运行汇总脚本会覆盖已有的 `metrics.json`。重新判分后应再次汇总，使指标与最新判分一致。重新评测从第 1 步开始生成新的运行文件夹。
