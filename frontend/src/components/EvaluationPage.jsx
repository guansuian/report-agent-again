import { useEffect, useRef, useState } from 'react';
import { Alert, Avatar, Button, Card, Collapse, ConfigProvider, Descriptions, Empty, List, Menu, Statistic, Table, Tag, Upload } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import companyLogo from '../assets/company-logo.svg';
import { Icon } from '../Icons.jsx';
import { EVALUATION_FILES, EVALUATION_PROJECTS, readEvaluationFolder } from '../lib/evaluationResults.js';
import '../evaluations.css';

const ACTION_LABELS = { tool: '调用工具', clarification: '追问', direct_answer: '直接回答' };
const VERDICTS = {
  pass: { label: '通过', color: 'success', alert: 'success' },
  fail: { label: '未通过', color: 'error', alert: 'error' },
  not_evaluable: { label: '无法判定', color: 'warning', alert: 'warning' },
};
const SLOT_VERDICTS = {
  ...VERDICTS,
  not_evaluable: { ...VERDICTS.not_evaluable, label: '无法评估' },
  not_run: { label: '未执行', color: 'default', alert: 'info' },
};
const PARAM_LABELS = {
  start_time: '开始日期', end_time: '结束日期', province: '省份', city: '城市', district: '区县', street: '街道',
  time_unit: '时间粒度', chart_type: '图表类型', region_level: '地区层级', region_codes: '地区代码',
  monitor_type: '蚊种', species: '蚊种名称', mosquito_codes: '蚊种代码', sex: '性别', sexes: '性别列表', dev_ids: '设备内部ID', device_type: '设备类型',
  top_n: '前几名', sort_by: '排序指标', sort_order: '排序方向', page: '页码', page_size: '每页条数',
  axes: '区间条件', sensor_type: '环境指标', group_by: '分组方式', metric: '统计指标', keyword: '关键词',
  current_period: '本期', previous_period: '对比期', artifact_handle: '产物编号', format: '文件格式',
  question: '追问内容', clarification_type: '追问类型', fields: '需要填写的字段', context: '追问原因',
  intervals: '区间划分', options: '可选答案',
  humidity_intervals: '湿度区间',
  habitat_codes: '生境代码', tenant_id: '租户ID', tenant_ids: '租户ID列表', dev_names: '设备名称',
  sensor_range: '环境均值范围', environment_filters: '环境范围筛选', include_zero: '包含无记录地区',
  lower: '下限', upper: '上限', lower_inclusive: '包含下限', upper_inclusive: '包含上限',
};

function JsonRecord({ value }) {
  return <pre className="evaluation-json">{JSON.stringify(value, null, 2)}</pre>;
}

function Decision({ action, tools = [] }) {
  return <div className="evaluation-decision"><span>{ACTION_LABELS[action] || '未采集到有效行动'}</span>
    {tools.map((name, index) => <code key={`${name}:${index}`}>{name}</code>)}
  </div>;
}

function CaseExpandIcon({ type, expanded, onClick, record }) {
  if (type === 'all') return null;
  return <Button type="text" size="small"
    aria-label={`${expanded ? '收起' : '展开'}用例 ${record.id}`} aria-expanded={expanded}
    className={`evaluation-expand${expanded ? ' is-expanded' : ''}`} icon={<Icon name="chevron-down" />}
    onClick={event => { event.stopPropagation(); onClick(event); }} />;
}

function CaseDetail({ record }) {
  const verdict = VERDICTS[record.grade.verdict];
  const calls = Array.isArray(record.actual?.tool_calls) ? record.actual.tool_calls : [];
  const history = Array.isArray(record.history) ? record.history : [];
  return <div className="evaluation-case-detail">
    {history.length > 0 && <section><h3>前序对话（固定历史）</h3>
      <Descriptions bordered size="small" column={1} items={history.map((message, index) => ({
        key: index, label: message.role === 'user' ? '用户' : 'AI',
        children: <p className="evaluation-question">{message.content}</p>,
      }))} />
    </section>}
    <section><h3>{history.length > 0 ? '当前用户输入（本次评测）' : '用户问题'}</h3><p className="evaluation-question">{record.input}</p></section>
    <section><h3>判分依据</h3><Alert type={verdict.alert} showIcon title={verdict.label}
      description={<ul className="evaluation-reasons">{record.grade.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
    /></section>
    {record.expected.required_slots?.length > 0 && <section><h3>期望追问的字段</h3><p>{record.expected.required_slots.map(name => PARAM_LABELS[name] || name).join('、')}</p></section>}
    {calls.map((call, index) => {
      if (!call || typeof call.name !== 'string') return null;
      const args = call.args && typeof call.args === 'object' ? call.args : {};
      const items = Object.entries(args).map(([key, value]) => ({
        key, label: <span>{PARAM_LABELS[key] || key}<small>{PARAM_LABELS[key] ? key : ''}</small></span>,
        children: value !== null && typeof value === 'object' ? <JsonRecord value={value} /> : <span className="evaluation-param-value">{value === null ? 'null' : String(value)}</span>,
      }));
      return <section key={call.id || index}><h3>AI 选择的工具：<code>{call.name}</code></h3>
        {items.length ? <Descriptions bordered size="small" column={{ xs: 1, md: 2 }} items={items} /> : <p>无调用参数</p>}
      </section>;
    })}
    {record.actual?.content && <section><h3>AI 回复</h3>
      {typeof record.actual.content === 'string' ? <p className="evaluation-question">{record.actual.content}</p> : <JsonRecord value={record.actual.content} />}
    </section>}
    {record.error && <Alert type="error" showIcon title="执行错误" description={<JsonRecord value={record.error} />} />}
    <div className="evaluation-case-meta"><code>{record.id}</code>
      {typeof record.duration_seconds === 'number' && <span>耗时 {record.duration_seconds.toFixed(2)} 秒</span>}
    </div>
    <Collapse size="small" items={[
      { key: 'record', label: '查看原始结果与判分（JSON）', children: <JsonRecord value={{
        id: record.id, expected: record.expected, status: record.status, actual: record.actual,
        error: record.error, duration_seconds: record.duration_seconds, grade: record.grade,
      }} /> },
      { key: 'context', label: '查看前置对话与状态', children: <JsonRecord value={{ history: record.history, initial_state: record.initial_state }} /> },
      { key: 'model', label: '查看模型请求与原始输出', children: <JsonRecord value={{ model_requests: record.model_requests, model_responses: record.model_responses }} /> },
    ]} />
  </div>;
}

function ParameterValue({ value }) {
  if (value !== null && typeof value === 'object') return <JsonRecord value={value} />;
  return <span className="evaluation-param-value">{value === null ? 'null' : String(value)}</span>;
}

function SlotStepDetail({ step }) {
  const verdict = SLOT_VERDICTS[step.grade.verdict];
  const notSent = step.status === 'not_run';
  const calls = Array.isArray(step.actual?.tool_calls) ? step.actual.tool_calls : [];
  const expected = step.expected;
  return <div className="evaluation-case-detail evaluation-slot-step">
    <section><h3>{notSent ? '预制用户消息（未发送）' : '本步用户输入'}</h3><p className="evaluation-question">{step.input}</p></section>
    <Alert type={verdict.alert} showIcon title={step.grade.verdict === 'not_run' && !notSent ? '本步未计分' : verdict.label}
      description={<ul className="evaluation-reasons">{step.grade.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>} />
    <Descriptions bordered size="small" column={{ xs: 1, md: 2 }} items={[
      { key: 'expected', label: '预期行动和工具', children: <Decision action={expected.action} tools={[expected.tool]} /> },
      { key: 'actual', label: '实际行动和工具', children: notSent ? '未执行' : <Decision action={step.actual?.action} tools={calls.map(call => call.name)} /> },
    ]} />
    {expected.required_slots?.length > 0 && <section><h3>应补问的信息</h3><p>{expected.required_slots.map(name => PARAM_LABELS[name] || name).join('、')}</p></section>}
    {expected.forbidden_slots?.length > 0 && <section><h3>不需要再问的信息</h3><p>{expected.forbidden_slots.map(name => PARAM_LABELS[name] || name).join('、')}</p></section>}
    {!notSent && expected.call_count !== undefined && <p>目标工具要求调用 {expected.call_count} 次，实际请求 {calls.filter(call => call.name === expected.tool).length} 次。</p>}
    {calls.map((call, index) => {
      const args = call.args && typeof call.args === 'object' ? call.args : {};
      const wanted = expected.args || {};
      const unset = expected.unset_slots || [];
      const keys = [...new Set([...Object.keys(wanted), ...unset, ...Object.keys(args)])];
      return <section key={call.id || index}><h3>参数对照：<code>{call.name}</code></h3>
        <Table className="evaluation-param-table" rowKey="name" size="small" pagination={false}
          dataSource={keys.map(name => ({ name }))} columns={[
            { title: '参数', dataIndex: 'name', width: '24%', render: name => <span>{PARAM_LABELS[name] || name}<small className="evaluation-field-name">{name}</small></span> },
            { title: '预期', key: 'expected', width: '38%', render: (_value, { name }) => unset.includes(name) ? '不限制（省略或 null）' : Object.hasOwn(wanted, name) ? <ParameterValue value={wanted[name]} /> : '本题未指定' },
            { title: '实际', key: 'actual', width: '38%', render: (_value, { name }) => Object.hasOwn(args, name) ? <ParameterValue value={args[name]} /> : '未填写' },
          ]} />
      </section>;
    })}
    {notSent && <p className="evaluation-muted">本步未执行，没有 AI 输出。</p>}
    {step.actual?.content && <section><h3>AI 回复</h3><ParameterValue value={step.actual.content} /></section>}
    {step.error && <Alert type="error" showIcon title="执行异常" description={<JsonRecord value={step.error} />} />}
    <Collapse size="small" items={[
      { key: 'raw', label: '查看本步原始记录与判分', children: <JsonRecord value={step} /> },
      { key: 'model', label: '查看模型请求与原始输出', children: <JsonRecord value={{ model_requests: step.model_requests, model_responses: step.model_responses }} /> },
    ]} />
  </div>;
}

function SlotCaseDetail({ record }) {
  const focus = record.steps.find(step => ['fail', 'not_evaluable'].includes(step.grade.verdict)) || record.steps[0];
  return <div className="evaluation-case-detail">
    <div className="evaluation-slot-total"><strong>本题得分：{record.grade.score === null ? '暂未确定' : `${record.grade.score} / ${record.grade.max_score}`}</strong>
      <span>共 {record.steps.length} 步，每步满分 1 分</span>
    </div>
    <Collapse defaultActiveKey={[String(focus.step)]} items={record.steps.map(step => {
      const verdict = SLOT_VERDICTS[step.grade.verdict];
      const label = step.grade.verdict === 'not_run' && step.status !== 'not_run' ? '未计分' : verdict.label;
      return { key: String(step.step), label: <div className="evaluation-step-label"><strong>第 {step.step} 步</strong><Tag color={verdict.color}>{label}</Tag><span>{step.grade.score === null ? '—' : `${step.grade.score} / 1 分`}</span></div>, children: <SlotStepDetail step={step} /> };
    })} />
  </div>;
}

const FORM_TYPE_LABELS = { date: '日期', text: '文本', textarea: '长文本', number: '数值', select: '单选', multi_select: '多选', checkbox: '勾选' };

function ClarificationCaseDetail({ record, judgeModel }) {
  const step = record.steps[0];
  const verdict = SLOT_VERDICTS[step.grade.verdict];
  const calls = step.actual?.tool_calls || [];
  const modelJudged = Object.hasOwn(step.grade, 'judge_response');
  const notRun = step.status === 'not_run';
  const executionError = step.status === 'error' || step.error;
  const source = modelJudged ? `判分模型 · ${judgeModel}` : notRun ? '未执行' : executionError ? '执行未完成' : '代码检查 · 行动与工具';
  return <article className="evaluation-case-detail evaluation-clarification-detail" aria-live="polite">
    <div><div className="evaluation-step-label"><strong>本题得分：{record.grade.score === null ? '暂未确定' : `${record.grade.score} / ${record.grade.max_score}`}</strong><Tag color={verdict.color}>{verdict.label}</Tag></div><code className="evaluation-field-name">{record.id}</code></div>
    <section><h3>用户问题</h3><p className="evaluation-question">{step.input}</p></section>
    <section><h3>本题期望</h3>
      <p className="evaluation-needed">应补问：{step.expected.required_slots.map(name => name === 'intervals' ? '温度区间' : PARAM_LABELS[name] || name).join('、')}</p>
      {step.expected.forbidden_slots?.length > 0 && <p className="evaluation-rule-note">不需要重复要求填写：{step.expected.forbidden_slots.map(name => PARAM_LABELS[name] || name).join('、')}</p>}
    </section>
    {calls.map((call, index) => {
      const args = call.args && typeof call.args === 'object' && !Array.isArray(call.args) ? call.args : {};
      if (call.name !== 'ask_clarification') return <section key={call.id || index}><h3>AI 实际行为</h3><p>请求调用 <code>{call.name}</code>。</p>
        <Descriptions bordered size="small" column={1} items={Object.entries(args).map(([name, value]) => ({
          key: name, label: <span>{PARAM_LABELS[name] || name}<small className="evaluation-field-name">{name}</small></span>, children: <ParameterValue value={value} />,
        }))} />
      </section>;
      const fields = Array.isArray(args.fields) ? args.fields : [];
      return <section key={call.id || index}><h3>AI 实际追问</h3>
        <div className="evaluation-actual-question"><ParameterValue value={args.question} /></div>
        {args.context && <p className="evaluation-rule-note"><ParameterValue value={args.context} /></p>}
        {fields.length > 0 && <Table size="small" className="evaluation-form-table" pagination={false} rowKey={(_field, fieldIndex) => fieldIndex}
          dataSource={fields.map(field => field && typeof field === 'object' ? field : { label: String(field) })}
          columns={[
            { title: '需要填写', key: 'label', render: (_value, field) => <span><ParameterValue value={field.label || field.name} /><small className="evaluation-field-name"><ParameterValue value={field.name} /></small></span> },
            { title: '类型', dataIndex: 'type', render: type => <ParameterValue value={FORM_TYPE_LABELS[type] || type || '未指定'} /> },
            { title: '必填', dataIndex: 'required', render: value => value === true ? '是' : value === false ? '否' : value === undefined ? '未指定' : <ParameterValue value={value} /> },
            { title: '选项', dataIndex: 'options', render: options => Array.isArray(options) ? options.join(' / ') : options ? <ParameterValue value={options} /> : '—' },
          ]} />}
        {Array.isArray(args.options) && args.options.length > 0 && <div className="evaluation-choice-options">{args.options.map((option, optionIndex) => <div key={optionIndex}>{optionIndex + 1}. <ParameterValue value={option} /></div>)}</div>}
      </section>;
    })}
    {notRun && <p className="evaluation-muted">本步未执行，没有 AI 输出。</p>}
    {step.actual?.content && <section><h3>AI 回复</h3><ParameterValue value={step.actual.content} /></section>}
    {step.error && <Alert type="error" showIcon title="执行异常" description={<JsonRecord value={step.error} />} />}
    <section><h3>判分来源：{source}</h3><Alert type={verdict.alert} showIcon title={verdict.label}
      description={<ul className="evaluation-reasons">{step.grade.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>} />
      {!modelJudged && <p className="evaluation-rule-note">{notRun ? '本题未执行，未调用判分模型。' : executionError ? '本题执行未完成，未进入模型判分。' : '本题未进入模型判分，结论来自代码检查。'}</p>}
    </section>
    <Collapse size="small" items={[
      { key: 'raw', label: '查看原始输出与判分记录', children: <JsonRecord value={{ actual: step.actual, grade: step.grade }} /> },
      { key: 'model', label: '查看被测模型请求与原始输出', children: <JsonRecord value={{ model_requests: step.model_requests, model_responses: step.model_responses }} /> },
    ]} />
  </article>;
}

function ClarificationCases({ evaluation }) {
  const { cases, grading } = evaluation;
  const initial = cases.find(record => record.grade.verdict !== 'pass') || cases[0];
  const [selectedId, setSelectedId] = useState(initial?.id);
  const selected = cases.find(record => record.id === selectedId);
  return <section className="evaluation-cases" aria-labelledby="evaluation-cases-title">
    <div className="evaluation-section-heading"><h2 id="evaluation-cases-title">用例详情 <span>{cases.length}</span></h2><p>选择一题，核对期望、实际表现和判分理由</p></div>
    {selected ? <div className="evaluation-clarification-layout"><List className="evaluation-clarification-list" aria-label="追问评测用例列表" dataSource={cases} renderItem={record => {
      const verdict = SLOT_VERDICTS[record.grade.verdict];
      const wanted = record.steps[0].expected.required_slots.map(name => name === 'intervals' ? '温度区间' : PARAM_LABELS[name] || name).join('、');
      return <List.Item key={record.id}><Button type="text" block className="evaluation-case-select" aria-pressed={selectedId === record.id}
        aria-label={`查看用例 ${record.id}`} onClick={() => setSelectedId(record.id)}>
        <div className="evaluation-case-select-heading"><strong>补问：{wanted}</strong><Tag color={verdict.color}>{verdict.label}</Tag></div>
        <p className="evaluation-question-preview">{record.steps[0].input}</p><small>{record.category?.replace(/^追问参数合理性-/, '')} · {record.grade.score === null ? '—' : `${record.grade.score}/${record.grade.max_score}分`}</small>
      </Button></List.Item>;
    }} /><ClarificationCaseDetail key={selected.id} record={selected} judgeModel={grading.judge_model} /></div> : <Empty description="本次运行没有用例" />}
  </section>;
}

function EvaluationSummary({ evaluation }) {
  const [expandedKeys, setExpandedKeys] = useState([]);
  const { folderName, run, metrics, cases } = evaluation;
  const isSlots = evaluation.kind === 'slots';
  const isClarification = evaluation.projectKey === 'clarification_cases';
  const columns = isSlots ? [
    { title: '用例', key: 'case', width: '23%', render: (_value, record) => <div className="evaluation-case-name"><strong>{record.category?.replace(/^基础参数提取-/, '') || record.id}</strong><small>{record.id}</small></div> },
    { title: '用户问题', key: 'input', render: (_value, record) => <p className="evaluation-question-preview">{record.steps[0].input}</p> },
    { title: '得分', key: 'score', width: 90, render: (_value, record) => <strong>{record.grade.score === null ? '—' : `${record.grade.score}/${record.grade.max_score}`}</strong> },
    { title: '结果', key: 'verdict', width: 110, render: (_value, record) => <Tag color={SLOT_VERDICTS[record.grade.verdict].color}>{SLOT_VERDICTS[record.grade.verdict].label}</Tag> },
  ] : [
    { title: '用例', key: 'case', render: (_value, record) => <div className="evaluation-case-name">
      <strong>{record.category?.replace(/^(基础工具|易混淆意图|行动决策|多轮意图)-/, '') || record.id}</strong><small>{record.id}</small>
    </div> },
    { title: '期望 → 实际', key: 'decision', render: (_value, record) => <div className="evaluation-decisions">
      <div><span className="evaluation-decision-label">期望</span><Decision action={record.expected.action} tools={record.expected.required_any_tools} /></div>
      <div><span className="evaluation-decision-label">实际</span><Decision action={record.grade.actual_action} tools={record.grade.actual_tools} /></div>
    </div> },
    { title: '判分', key: 'verdict', width: 105, render: (_value, record) => {
      const verdict = VERDICTS[record.grade.verdict];
      return <Tag color={verdict.color}>{verdict.label}</Tag>;
    } },
  ];
  return <>
    <div className="evaluation-run" role="status">
      <div><Icon name="task" /><strong>{folderName}</strong><Tag color="success">3 个文件已读取</Tag></div>
      <p>{run.model} · {isSlots && `${run.version} · `}{new Date(run.started_at).toLocaleString('zh-CN', { hour12: false })} · {isSlots ? '按步骤计分' : '只评首次决策，不执行工具'}</p>
      {isClarification && <div className="evaluation-judge-meta"><span>被测模型：<strong>{run.model}</strong></span><span>判分模型：<strong>{evaluation.grading.judge_model}</strong></span>
        <Collapse size="small" items={[{ key: 'prompt', label: '查看本次判分提示词', children: <><code>{evaluation.grading.judge_prompt.path}</code><pre className="evaluation-json">{evaluation.grading.judge_prompt.content}</pre></> }]} />
      </div>}
    </div>
    {isSlots ? <div className="evaluation-stats evaluation-slot-stats" aria-label="槽位评测指标">
      <Card size="small"><Statistic title="总题数" value={metrics.total_cases} suffix="题" /><p className="evaluation-metric-note">通过 {metrics.passed} · 未通过 {metrics.failed} · 无法评估 {metrics.not_evaluable}</p></Card>
      <Card size="small"><Statistic title="实际得分 / 可评题目满分" value={metrics.total_score} formatter={() => metrics.evaluable_cases ? `${metrics.total_score} / ${metrics.evaluable_max_score}` : '—'} /><p className="evaluation-metric-note">可评 {metrics.evaluable_cases} / {metrics.total_cases} 题</p></Card>
      <Card size="small"><Statistic title="得分率" value={metrics.score_rate_percent} precision={2} formatter={metrics.score_rate_percent === null ? () => '—' : undefined} suffix={metrics.score_rate_percent === null ? undefined : '%'} /><p className="evaluation-metric-note">实际得分 ÷ 可评题目满分</p></Card>
      <Card size="small"><Statistic title="可评题目占比" value={metrics.evaluable_coverage_percent} precision={2} formatter={metrics.evaluable_coverage_percent === null ? () => '—' : undefined} suffix={metrics.evaluable_coverage_percent === null ? undefined : '%'} /><p className="evaluation-metric-note">可评题数 ÷ 总题数</p></Card>
    </div> : <div className="evaluation-stats" aria-label="评测指标">
      <Card size="small"><Statistic title="总用例数" value={metrics.total_cases} suffix="题" /></Card>
      <Card size="small"><Statistic title="通过 / 未通过 / 无法判定" value={metrics.passed}
        formatter={() => <span className="evaluation-counts">{metrics.passed}<small> / {metrics.failed} / {metrics.not_evaluable}</small></span>} /></Card>
      <Card size="small"><Statistic title="准确率" value={metrics.accuracy_percent} precision={2}
        formatter={metrics.accuracy_percent === null ? () => '—' : undefined} suffix={metrics.accuracy_percent === null ? undefined : '%'} />
        <p className="evaluation-metric-note">{metrics.accuracy_percent === null ? '没有可判定用例' : '通过 ÷（通过 + 未通过）'}</p>
      </Card>
      <Card size="small"><Statistic title="可判定覆盖率" value={metrics.evaluable_coverage_percent} precision={2}
        formatter={metrics.evaluable_coverage_percent === null ? () => '—' : undefined} suffix={metrics.evaluable_coverage_percent === null ? undefined : '%'} />
        <p className="evaluation-metric-note">{metrics.evaluable_coverage_percent === null ? '没有用例' : '（通过 + 未通过）÷ 总用例'}</p>
      </Card>
    </div>}
    {isClarification ? <ClarificationCases evaluation={evaluation} /> : <section className="evaluation-cases" aria-labelledby="evaluation-cases-title">
      <div className="evaluation-section-heading"><h2 id="evaluation-cases-title">用例明细 <span>{cases.length}</span></h2><p>点击用例，展开问题、判分依据和调用参数</p></div>
      <Table rowKey="id" dataSource={cases} columns={columns} pagination={false} size="middle"
        components={{ ExpandIcon: CaseExpandIcon }}
        expandable={{
          expandedRowKeys: expandedKeys, expandRowByClick: true, columnWidth: 44,
          onExpand: (expanded, record) => setExpandedKeys(expanded ? [record.id] : []),
          expandedRowRender: record => isSlots ? <SlotCaseDetail record={record} /> : <CaseDetail record={record} />,
        }}
        locale={{ emptyText: '本次运行没有用例' }}
      />
    </section>}
  </>;
}

export function EvaluationPage({ userId, onBack, onLogout }) {
  const [projectKey, setProjectKey] = useState('base_cases');
  const [evaluation, setEvaluation] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const titleRef = useRef(null);
  const project = EVALUATION_PROJECTS.find(item => item.key === projectKey);
  const groupLabel = project.kind === 'slots' ? '槽位填充与条件继承' : '意图与行动决策';
  const isClarification = project.key === 'clarification_cases';

  useEffect(() => { titleRef.current?.focus(); }, []);

  function selectProject({ key }) {
    if (key === projectKey) return;
    setProjectKey(key);
    setEvaluation(null);
    setError('');
  }

  async function importFolder(fileList) {
    const files = Array.from(fileList);
    if (!files.length) return;
    setLoading(true);
    setError('');
    setEvaluation(null);
    try {
      const result = await readEvaluationFolder(files, projectKey);
      setEvaluation(result);
    } catch (error) {
      setError(error.message);
    } finally {
      setLoading(false);
    }
  }

  return <ConfigProvider locale={zhCN} theme={{ token: { colorPrimary: '#6550d7', borderRadius: 10, fontSize: 15 } }}>
    <div className="evaluation-page">
      <header className="evaluation-topbar">
        <div className="evaluation-brand"><a href="#" aria-label="返回报表对话" onClick={event => { event.preventDefault(); onBack(); }}><img src={companyLogo} alt="银河星尘" width="136" height="30" /></a><span>/</span><strong>评测中心</strong></div>
        <div className="evaluation-account"><Button type="text" icon={<Avatar size="small" icon={<Icon name="user" />} />} onClick={() => { window.location.hash = '/profile'; }} aria-label="打开用户管理"><span className="current-user">{userId}</span></Button><Button type="text" onClick={onLogout}>退出登录</Button></div>
      </header>
      <div className="evaluation-layout">
        <aside className="evaluation-sidebar" aria-label="评测项目">
          <Button type="text" icon={<Icon name="arrow-left" />} onClick={onBack}>返回聊天</Button>
          <p className="evaluation-nav-label">评测项目</p>
          <Menu mode="inline" selectedKeys={[projectKey]} onClick={selectProject} disabled={loading} items={[
            ...['intent', 'slots'].map(kind => ({ type: 'group', label: kind === 'slots' ? '槽位填充与条件继承' : '意图与行动决策', children: EVALUATION_PROJECTS.filter(item => item.kind === kind).map(item => ({ key: item.key, icon: <Icon name="chart" />, label: item.label })) })),
          ]} />
          <p className="evaluation-local-note">文件只在浏览器本地读取<br />刷新后需要重新选择文件夹</p>
        </aside>
        <main className="evaluation-content" aria-busy={loading}>
          <div className="evaluation-heading"><p>{groupLabel}{isClarification && ' · 第三层'}</p><h1 ref={titleRef} tabIndex={-1}>{project.label}</h1><span>{isClarification ? '看 AI 有没有问全、有没有重复问，以及有没有强迫增加条件。' : project.kind === 'slots' ? '查看每题得分、每步表现，以及预期参数和实际参数。' : '查看一次评测的指标，以及每道题的判断结果。'}</span></div>
          <Upload.Dragger className={`evaluation-import${isClarification && evaluation ? ' is-compact' : ''}`} directory multiple fileList={[]} showUploadList={false} disabled={loading}
            beforeUpload={(file, files) => {
              // Ant Design 已收集完整文件夹；只启动一次读取，并禁止上传。
              if (file === files[0]) void importFolder(files);
              return Upload.LIST_IGNORE;
            }}>
            <p className="evaluation-drop-icon"><Icon name="input" /></p>
            <div className="evaluation-import-copy"><h2>{loading ? '正在读取评测文件…' : '把一次评测的运行文件夹拖到这里'}</h2>
            <p>自动读取 {EVALUATION_FILES.join('、')}</p>
            <p>从 <code>artifacts/evals/{project.kind}/{project.key}/</code> 中选择一次运行。</p></div>
            <Button type="primary" loading={loading}>{isClarification && evaluation ? '更换文件夹' : '或选择文件夹'}</Button>
          </Upload.Dragger>
          {error && <div className="evaluation-import-error" role="alert"><Alert type="error" showIcon title="导入失败" description={error} /></div>}
          {loading ? <div className="evaluation-empty" role="status"><span className="spinner" />正在读取评测文件…</div>
            : evaluation ? <EvaluationSummary key={evaluation.folderName} evaluation={evaluation} />
              : !error && <Empty className="evaluation-empty" image={Empty.PRESENTED_IMAGE_SIMPLE} description="选择文件夹后，查看评测指标与用例明细" />}
        </main>
      </div>
    </div>
  </ConfigProvider>;
}
