# 交接：槽位填充规则、评估与汇报

**更新时间：** 2026-12-10T10:01:34+08:00
**分支：** main，HEAD 9b85504
**状态：** 本轮请求全部完成，无运行中的评估；下一步由用户指定。

## 当前规则（V4，优先于旧交接）

- 用户已明确放宽规则：“湿度最低40%”表示下限40、上限null，直接查询；只给上限时下限为null，不强制追问另一侧。
- 仍追问：区间完全未定义、多个区间重叠或存在歧义、明确要更换边界但未给新值。日期缺项仍按原要求追问。
- 旧交接中“单边直接查询不是用户预期”已经过时，不得继续按该旧要求实现或判分。
- 当前描述在 `backend/packages/harness/core/tools/report/environment_distribution.py:237`；系统提示词中的单侧边界强制追问规则已删除。
- 新预期适用于 axes、sensor_range、environment_filters；底层本已支持null，未新增转换、兼容或回退逻辑。环境相关性工具描述尚未显式补充同样规则。

## 版本与成绩

| 版本 | 规则及范围 | 最终成绩 |
| --- | --- | --- |
| V0 | 原始提示词，页面为两次运行平均 | 206/234步（88.03%）；勿当作单次成绩 |
| V1 | 严格边界追问写在系统提示词；全量148题 | 129/148题；206/234步（88.03%） |
| V2 | 将严格规则移入环境分布工具描述；全量148题 | 135/148题；215/234步（91.88%） |
| V3 | 工具规则改为四条短句；仅两类75题 | 62/75题；99/119步（83.19%） |
| V4 | 允许单侧数值无界，并修改评测预期；仅两类75题 | 74/75题；117/119步（98.32%） |

- 两类指“追问参数合理性”和“追问后的参数补充”。V4分别为36/36步、81/83步，0题无法评估；无连接异常、空返回、补测或人工改分。
- V4唯一失败：`slots-complete-r05-correlation-zero-lower-001`。相关性查询本来只缺日期，模型却额外强制填写温度下限；复核保留失败0/2，第二步未执行。不要自行把它改为通过。
- V4调整18题输入或预期，其中8道多轮题改为补日期等真实缺项；清除三类48题备注中的旧规则。ID、批次、题数和步骤数仍为148题、234步，详见评测README。
- V4改变了评测口径，不能把相对V3的涨分全部归因于提示词改善，也不能拿旧ID直接复用旧分数。其他三类尚未按V4重测。
- 所有本轮运行被测和判分模型均为deepseek-flash，固定参考日期2026-12-08，空记忆、移除writer、固定业务工具结果，不访问真实业务接口。
- 首步失败后停止本题，后续未运行步骤仍计入整题满分。原始单次基线batch_reassessment_20261208为130/148题、206/234步，勿与V0平均混淆。

## 并发与异常

- `evals/slots/run.py`支持可选`--concurrency`，当前默认50；严格整批结束再启动下一批，不是完成一题就补一题。同一题多轮顺序执行，失败即停，输入输出结构和题目顺序保持一致。
- 早期并发运行曾遇到SSL握手中断：异常链最后为SSLEOFError / UNEXPECTED_EOF_WHILE_READING；没有收到回复，不等于模型成功返回空内容，不能直接认定DeepSeek并发额度不足。
- V2最终结果来自run03首轮110道可评题加38道异常题整题补测；V3有1道连接异常整题补测。保留原记录、明确选取补测来源，不按分数挑结果。
- 用户要衡量从发布任务到助手完成的总等待时间，由用户自行计时；不要再额外掐评估脚本耗时。
- 后续运行优先复用现有入口；固定日期、脱敏等可在命令内处理，不另造重复的启动.py。保存metadata必须递归脱敏，真实模型配置不变；不要打印完整配置或对象，嵌套记忆配置可能含凭据。

## 页面与验证

- `artifacts/report-agent-swimlane.html`已包含V0～V4，各版独立小节、累计曲线、折叠规则与真实问题案例。V3/V4只绘制两类75题，V4明确标为新口径；历史版本保留原数据。
- 已通过ID/关联、JSON数据、脚本语法、图表切换与悬浮值检查，以及宽窄尺寸ECharts SVG渲染；V0～V3内容及数据核对保持原样。
- 实际浏览器预览未做：此前CUA拒绝file://并明确禁止替代路线绕过，不通过HTTP等方式规避。
- 最近离线检查：`.venv/bin/python -m pytest evals/slots backend/tests/test_environment_distribution.py backend/tests/test_environment_correlation.py -q`，167项通过。后续只删除一条重复描述，实际工具描述导入检查通过。

## 关键文件

- `AGENTS.md`：项目规则；评估用`.agents/skills/agent-evaluation/SKILL.md`，页面维护用sidebar-report技能。
- `evals/slots/README.md`、`evals/slots/datasets/`：V4口径、18题变更清单、正式题库与运行命令；`test_slots_eval.py`、`test_slot_concurrency.py`为离线验证。
- `artifacts/evals/slots/runs/prompt_clarify_memory_20261209/REPORT.md`：V1完整报告。
- `artifacts/evals/slots/summaries/tool_clarification_v2_run03_reviewed_20261209/REPORT.md`：V2最终报告与来源。
- `artifacts/evals/slots/summaries/tool_clarification_v3_two_layers_20261209/REPORT.md`：V3两类报告与来源。
- `artifacts/evals/slots/runs/tool_clarification_v4_two_layers_20261209/REPORT.md`：V4报告；同目录含summary、assistant_review、verification、diagnostics、工具描述和系统提示词快照。
- `artifacts/report-agent-swimlane.html`：当前汇报页面。
- 早期V2目录tool_clarification_v2_20261209及其connection_retry、对应汇总，以及run02目录已按用户要求删除，不恢复、不引用为当前成绩。
- 工作区外实验记录：`/Applications/github我的本地仓库/notebook/实习经历2/报表agent（A方案-v4）/评测/槽位填充与条件继承/对照实验.md`。本会话未更新V2～V4，写入需权限，不视为最新口径。

## 下一步与限制

1. 新对话先读AGENTS.md和本交接，轻量核对分支、当前工具描述及V4报告，等待用户说明下一步；不自动修改或运行收费评估。
2. 工作区有大量既有暂存、未暂存、未跟踪内容，不清理、回滚或批量提交。意图评估未纳入本次修改。
3. 用户偏好短句、简单实现；SCOPE只讨论范围，ELI5简短解释。无授权不引入兼容、回退或扩展修改范围。
