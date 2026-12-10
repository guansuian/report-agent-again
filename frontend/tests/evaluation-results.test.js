import assert from 'node:assert/strict';
import test from 'node:test';
import { EVALUATION_FILES, EVALUATION_PROJECTS, readEvaluationFolder } from '../src/lib/evaluationResults.js';

function documents() {
  return {
    'results.json': {
      dataset_name: '意图与行动决策评测集-基础工具覆盖',
      mode: 'first_decision', model: 'deepseek-flash', started_at: '2026-11-27T03:45:45Z',
      results: [
        { id: 'compose', input: '查询蚊种构成', expected: { action: 'tool', required_any_tools: ['species_compose'] }, actual: { action: 'tool', tool_calls: [] } },
        { id: 'trend', input: '查询每天的变化', expected: { action: 'tool', required_any_tools: ['species_trend'] }, actual: { action: 'tool', tool_calls: [] } },
      ],
    },
    // 故意与结果文件顺序不同，确保按 ID 关联。
    'graded_results.json': [
      { id: 'trend', verdict: 'fail', expected_action: 'tool', actual_action: 'tool', actual_tools: ['species_compose'], reasons: ['期望调用 species_trend，实际未调用。'] },
      { id: 'compose', verdict: 'pass', expected_action: 'tool', actual_action: 'tool', actual_tools: ['species_compose'], reasons: ['行动及工具选择符合期望。'] },
    ],
    'metrics.json': { total_cases: 2, passed: 1, failed: 1, not_evaluable: 0, accuracy_percent: 50, evaluable_coverage_percent: 100 },
  };
}

function folder(data, folderName = '一次评测') {
  return Object.entries(data).map(([name, content]) => ({
    name, webkitRelativePath: `${folderName}/${name}`, text: async () => JSON.stringify(content),
  }));
}

test('从相对目录读取三个文件，按 ID 关联，不上传也不读取其他文件', async t => {
  t.mock.method(globalThis, 'fetch', () => { throw new Error('不应发起请求'); });
  const files = folder(documents(), '换一台电脑的运行目录');
  files.push({ name: 'trace.json', webkitRelativePath: '换一台电脑的运行目录/extra/trace.json', text: () => { throw new Error('不应读取'); } });
  const result = await readEvaluationFolder(files, 'base_cases');
  assert.equal(result.folderName, '换一台电脑的运行目录');
  assert.equal(result.cases[0].grade.verdict, 'pass');
  assert.equal(result.cases[1].grade.verdict, 'fail');
  assert.deepEqual(result.cases[1].grade.actual_tools, ['species_compose']);
  assert.equal(result.metrics.accuracy_percent, 50);
});

test('执行出错且没有 actual 的用例仍展示无法判定，空比率保留 null', async () => {
  const data = documents();
  data['results.json'].results = [{ id: 'error', input: '查询总量', expected: { action: 'tool' }, status: 'error', actual: null, error: { message: '模型请求超时' } }];
  data['graded_results.json'] = [{ id: 'error', verdict: 'not_evaluable', expected_action: 'tool', actual_action: null, actual_tools: [], reasons: ['执行未完成。'] }];
  data['metrics.json'] = { total_cases: 1, passed: 0, failed: 0, not_evaluable: 1, accuracy_percent: null, evaluable_coverage_percent: 0 };
  const result = await readEvaluationFolder(folder(data), 'base_cases');
  assert.equal(result.cases[0].grade.verdict, 'not_evaluable');
  assert.equal(result.cases[0].actual, null);
  assert.equal(result.metrics.accuracy_percent, null);
  assert.equal(result.metrics.evaluable_coverage_percent, 0);
});

test('缺文件、选择父目录、多个运行目录时给出明确提示', async () => {
  await assert.rejects(readEvaluationFolder([], 'base_cases'), /一次评测运行/);
  const files = folder(documents());
  await assert.rejects(readEvaluationFolder(files.slice(0, 2), 'base_cases'), /缺少：metrics.json/);
  const parent = files.map(file => ({ ...file, webkitRelativePath: `intent/${file.webkitRelativePath}` }));
  await assert.rejects(readEvaluationFolder(parent, 'base_cases'), /直接包含这三个文件/);
  await assert.rejects(readEvaluationFolder([...files, ...folder(documents(), '另一次运行')], 'base_cases'), /一次评测运行/);
});

test('JSON 损坏时指出文件名，不展示部分结果', async () => {
  for (const name of EVALUATION_FILES) {
    const files = folder(documents());
    files.find(file => file.name === name).text = async () => '{broken';
    await assert.rejects(readEvaluationFolder(files, 'base_cases'), error => error.message.includes(name) && error.message.includes('JSON'));
  }
});

test('ID 缺失、重复或对应不上时拒绝混合展示', async () => {
  const duplicateGrades = documents();
  duplicateGrades['graded_results.json'][1].id = 'trend';
  await assert.rejects(readEvaluationFolder(folder(duplicateGrades), 'base_cases'), /ID.*不能重复/);
  const duplicateResults = documents();
  duplicateResults['results.json'].results[1].id = 'compose';
  await assert.rejects(readEvaluationFolder(folder(duplicateResults), 'base_cases'), /ID.*不能重复/);
  const missingGrade = documents();
  missingGrade['graded_results.json'][0].id = 'other';
  await assert.rejects(readEvaluationFolder(folder(missingGrade), 'base_cases'), /缺少 trend 的判分/);
});

test('无法识别的判分或不一致的指标不会被当成通过', async () => {
  const badGrade = documents();
  badGrade['graded_results.json'][0].verdict = 'completed';
  await assert.rejects(readEvaluationFolder(folder(badGrade), 'base_cases'), /判分记录格式/);
  const badMetrics = documents();
  badMetrics['metrics.json'].passed = 2;
  await assert.rejects(readEvaluationFolder(folder(badMetrics), 'base_cases'), /用例数量与判分记录不一致/);
  const badPercent = documents();
  badPercent['metrics.json'].accuracy_percent = 101;
  await assert.rejects(readEvaluationFolder(folder(badPercent), 'base_cases'), /accuracy_percent/);
});

test('空结果文件夹不把零分母比率转换成 0% 或 100%', async () => {
  const data = documents();
  data['results.json'].results = [];
  data['graded_results.json'] = [];
  data['metrics.json'] = { total_cases: 0, passed: 0, failed: 0, not_evaluable: 0, accuracy_percent: null, evaluable_coverage_percent: null };
  const result = await readEvaluationFolder(folder(data), 'base_cases');
  assert.deepEqual(result.cases, []);
  assert.equal(result.metrics.accuracy_percent, null);
  assert.equal(result.metrics.evaluable_coverage_percent, null);
});

test('基础覆盖和易混淆对照使用各自的数据集名称，不受运行文件夹名字影响', async () => {
  for (const project of EVALUATION_PROJECTS.filter(item => item.kind === 'intent')) {
    const data = documents();
    data['results.json'].dataset_name = project.datasetName;
    const result = await readEvaluationFolder(folder(data, '相同的运行编号'), project.key);
    assert.equal(result.run.dataset_name, project.datasetName);
  }
});

function slotDocuments() {
  const model = 'qwen3:4b-q4_K_M';
  const version = 'v0.1.0';
  const expected = { action: 'tool', tool: 'species_compose', call_count: 1, args: { province: '广东省' }, unset_slots: ['city'] };
  const specifications = [
    { id: 'correct', category: '基础参数提取-地区与层级', steps: [{ input: '查询广东省总量。', expected }] },
    { id: 'wrong', category: '基础参数提取-地区与层级', steps: [{ input: '查询广东省总量。', expected }, { input: '改查福建省。', expected }] },
    { id: 'timeout', category: '基础参数提取-时间与粒度', steps: [{ input: '请补充日期。', expected }, { input: '11月1日至7日。', expected }] },
  ];
  const actual = { action: 'tool', content: '', tool_calls: [{ name: 'species_compose', args: { province: '广东省' }, id: 'call-1' }] };
  const records = specifications.map(caseSpec => ({
    id: caseSpec.id, category: caseSpec.category, status: 'completed', stop_step: caseSpec.id === 'correct' ? null : caseSpec.id === 'wrong' ? 1 : 2,
    steps: caseSpec.steps.map((step, index) => ({
      step: index + 1, input: step.input, status: caseSpec.id === 'wrong' && index === 1 ? 'not_run' : caseSpec.id === 'timeout' && index === 1 ? 'error' : 'completed',
      actual: caseSpec.id !== 'correct' && index === 1 ? null : actual,
      error: caseSpec.id === 'timeout' && index === 1 ? { type: 'TimeoutError', message: '请求超时' } : null,
      model_requests: [], model_responses: [],
    })),
  }));
  const gradeStep = (step, verdict, score) => ({ step, verdict, score, reasons: [verdict === 'fail' ? '省份填写错误。' : verdict === 'not_run' ? '前一步未通过。' : verdict === 'not_evaluable' ? '请求超时。' : '本步正确。'] });
  return {
    'results.json': { mode: 'multi_step_slots', model, version, started_at: '2026-12-01T03:00:00Z', dataset: { version: 1, name: '基础参数提取评测集', cases: specifications }, results: records },
    'graded_results.json': { model, version, source: 'results.json', results: [
      { id: 'correct', category: specifications[0].category, verdict: 'pass', score: 1, max_score: 1, steps: [gradeStep(1, 'pass', 1)] },
      { id: 'wrong', category: specifications[1].category, verdict: 'fail', score: 0, max_score: 2, steps: [gradeStep(1, 'fail', 0), gradeStep(2, 'not_run', null)] },
      { id: 'timeout', category: specifications[2].category, verdict: 'not_evaluable', score: null, max_score: 2, steps: [gradeStep(1, 'pass', 1), gradeStep(2, 'not_evaluable', null)] },
    ] },
    'metrics.json': { model, version, total_cases: 3, evaluable_cases: 2, passed: 1, failed: 1, not_evaluable: 1, total_score: 1, evaluable_max_score: 3, score_rate_percent: 33.33, evaluable_coverage_percent: 66.67 },
  };
}

test('槽位评测按用例ID和步骤序号关联，保留预期、0分、未执行和超时记录', async t => {
  t.mock.method(globalThis, 'fetch', () => { throw new Error('本地导入不应上传文件'); });
  const data = slotDocuments();
  data['results.json'].results.reverse();
  data['graded_results.json'].results.reverse();
  data['results.json'].results.find(row => row.id === 'wrong').steps.reverse();
  data['graded_results.json'].results.find(row => row.id === 'wrong').steps.reverse();
  const evaluation = await readEvaluationFolder(folder(data, '拖入的运行文件夹'), 'basic_extraction_cases');
  assert.equal(evaluation.kind, 'slots');
  assert.deepEqual(evaluation.cases.map(row => row.id), ['correct', 'wrong', 'timeout']);
  assert.deepEqual(evaluation.cases[0].steps[0].expected.args, { province: '广东省' });
  assert.equal(evaluation.cases[1].grade.score, 0);
  assert.equal(evaluation.cases[1].grade.max_score, 2);
  assert.equal(evaluation.cases[1].steps[1].grade.verdict, 'not_run');
  assert.equal(evaluation.cases[1].steps[1].actual, null);
  assert.equal(evaluation.cases[2].grade.score, null);
  assert.equal(evaluation.cases[2].steps[0].grade.score, 1);
  assert.equal(evaluation.cases[2].steps[1].error.type, 'TimeoutError');
  assert.equal(evaluation.metrics.total_score, 1);
});

test('全部无法评估时，槽位得分率保留null，部分完成的步骤分数不加入总分', async () => {
  const data = slotDocuments();
  data['results.json'].dataset.cases = [data['results.json'].dataset.cases[2]];
  data['results.json'].results = [data['results.json'].results[2]];
  data['graded_results.json'].results = [data['graded_results.json'].results[2]];
  Object.assign(data['metrics.json'], { total_cases: 1, evaluable_cases: 0, passed: 0, failed: 0, total_score: 0, evaluable_max_score: 0, score_rate_percent: null, evaluable_coverage_percent: 0 });
  const evaluation = await readEvaluationFolder(folder(data), 'basic_extraction_cases');
  assert.equal(evaluation.metrics.score_rate_percent, null);
  assert.equal(evaluation.metrics.total_score, 0);
  assert.equal(evaluation.cases[0].steps[0].grade.score, 1);
});

test('槽位文件中模型、版本、用例集或步骤不匹配时提示原因', async () => {
  const wrongModel = slotDocuments();
  wrongModel['graded_results.json'].model = 'another-model';
  await assert.rejects(readEvaluationFolder(folder(wrongModel), 'basic_extraction_cases'), /模型或版本不一致/);
  const wrongDataset = slotDocuments();
  wrongDataset['results.json'].dataset.name = '槽位评测临时样例';
  await assert.rejects(readEvaluationFolder(folder(wrongDataset), 'basic_extraction_cases'), /用例集为/);
  const missingStep = slotDocuments();
  missingStep['graded_results.json'].results[1].steps.pop();
  await assert.rejects(readEvaluationFolder(folder(missingStep), 'basic_extraction_cases'), /步骤记录数量不一致/);
  const wrongInput = slotDocuments();
  wrongInput['results.json'].results[0].steps[0].input = '其他题的问题';
  await assert.rejects(readEvaluationFolder(folder(wrongInput), 'basic_extraction_cases'), /用户输入、预期或步骤序号不一致/);
  const duplicateStep = slotDocuments();
  duplicateStep['graded_results.json'].results[1].steps[1].step = 1;
  await assert.rejects(readEvaluationFolder(folder(duplicateStep), 'basic_extraction_cases'), /步骤序号.*不能重复/);
});

test('槽位汇总分数未更新、步骤判分矛盾时，不展示误导成绩', async () => {
  const stale = slotDocuments();
  stale['metrics.json'].total_score = 2;
  await assert.rejects(readEvaluationFolder(folder(stale), 'basic_extraction_cases'), /题数或得分与判分不一致/);
  const wrongScore = slotDocuments();
  wrongScore['graded_results.json'].results[0].steps[0].score = 0;
  await assert.rejects(readEvaluationFolder(folder(wrongScore), 'basic_extraction_cases'), /得分与判分不一致/);
});

test('两种评测各自读取其文件格式，不自动转换或切换项目', async () => {
  await assert.rejects(readEvaluationFolder(folder(documents()), 'basic_extraction_cases'), /槽位评测执行器/);
  await assert.rejects(readEvaluationFolder(folder(slotDocuments()), 'base_cases'), /首次决策结果/);
  const directFiles = folder(slotDocuments()).map(file => ({ ...file, webkitRelativePath: file.name }));
  await assert.rejects(readEvaluationFolder(directFiles, 'basic_extraction_cases'), /一次评测运行的文件夹/);
});

test('选错评测项目时提示切换，不把对照评测显示成基础覆盖', async () => {
  const files = folder(documents());
  await assert.rejects(readEvaluationFolder(files, 'contrast_cases'), /当前选择“易混淆意图对照”，文件属于“基础工具覆盖”/);
  const contrast = documents();
  contrast['results.json'].dataset_name = EVALUATION_PROJECTS[1].datasetName;
  await assert.rejects(readEvaluationFolder(folder(contrast), 'base_cases'), /当前选择“基础工具覆盖”，文件属于“易混淆意图对照”/);
  await assert.rejects(readEvaluationFolder(files, 'unknown'), /请选择要查看的评测项目/);
});

function clarificationDocuments() {
  const model = 'tested-model';
  const judgeModel = 'judge-model';
  const version = 'v0.1.0';
  const expected = { action: 'clarification', tool: 'ask_clarification', call_count: 1,
    required_slots: ['start_time', 'end_time'], forbidden_slots: ['province'] };
  const specifications = ['correct', 'wrong', 'review'].map(id => ({ id, category: '追问参数合理性-缺少日期',
    steps: [{ input: '请查询广东省的蚊虫监测总量。', expected }] }));
  const args = { question: '请提供本次统计的时间范围。', clarification_type: 'missing_info', context: '广东省已经确定。',
    fields: [{ name: 'start_time', label: '开始日期', type: 'date', required: true },
      { name: 'end_time', label: '结束日期', type: 'date', required: true }], options: ['自定义时间范围'] };
  const results = specifications.map(item => ({ id: item.id, category: item.category, status: 'completed', steps: [{
    step: 1, input: item.steps[0].input, status: 'completed', error: null,
    actual: { action: item.id === 'wrong' ? 'tool' : 'clarification', content: '', invalid_tool_calls: [],
      tool_calls: [{ name: item.id === 'wrong' ? 'species_trend' : 'ask_clarification', args: item.id === 'wrong' ? { end_time: '2026-12-02' } : args, id: item.id }] },
    model_requests: [], model_responses: [],
  }] }));
  const grades = specifications.map((item, index) => {
    const verdict = ['pass', 'fail', 'not_evaluable'][index];
    const score = [1, 0, null][index];
    const step = { step: 1, verdict, score, reasons: [index === 0 ? '已问全日期，未重复询问省份。' : index === 1 ? '没有调用追问工具。' : '判分模型请求超时。'] };
    if (index !== 1) step.judge_response = index === 0 ? JSON.stringify({ verdict, reasons: step.reasons }) : null;
    return { id: item.id, category: item.category, verdict, score, max_score: 1, steps: [step] };
  });
  return {
    'results.json': { mode: 'multi_step_slots', model, version, started_at: '2026-12-02T07:40:22Z', dataset: { version: 1, name: '追问参数合理性评测集', cases: specifications }, results },
    'graded_results.json': { model, version, judge_model: judgeModel, judge_prompt: { path: 'evals/slots/prompts/clarification_grader.md', content: '<role>你是追问评测员。</role>' }, results: grades },
    'metrics.json': { model, version, judge_model: judgeModel, total_cases: 3, evaluable_cases: 2, passed: 1, failed: 1, not_evaluable: 1, total_score: 1, evaluable_max_score: 2, score_rate_percent: 50, evaluable_coverage_percent: 66.67 },
  };
}

test('追问评测保留双模型、提示词、表单、模型回复和代码判分，不调用模型或重判', async t => {
  t.mock.method(globalThis, 'fetch', () => { throw new Error('读取评测结果不应调用模型或上传'); });
  const data = clarificationDocuments();
  data['graded_results.json'].results.reverse();
  const evaluation = await readEvaluationFolder(folder(data), 'clarification_cases');
  assert.equal(evaluation.projectKey, 'clarification_cases');
  assert.equal(evaluation.run.model, 'tested-model');
  assert.equal(evaluation.grading.judge_model, 'judge-model');
  assert.equal(evaluation.grading.judge_prompt.content, '<role>你是追问评测员。</role>');
  const [correct, wrong, review] = evaluation.cases;
  assert.deepEqual(correct.steps[0].actual.tool_calls[0].args.fields.map(field => field.label), ['开始日期', '结束日期']);
  assert.equal(correct.steps[0].grade.judge_response, data['graded_results.json'].results.find(row => row.id === 'correct').steps[0].judge_response);
  assert.equal(Object.hasOwn(wrong.steps[0].grade, 'judge_response'), false);
  assert.equal(wrong.steps[0].actual.tool_calls[0].name, 'species_trend');
  assert.equal(review.grade.verdict, 'not_evaluable');
  assert.equal(review.steps[0].grade.judge_response, null);
  assert.equal(evaluation.metrics.score_rate_percent, 50);
});

test('追问评测的判分模型信息不全或与汇总不一致时给出提示', async () => {
  const missingModel = clarificationDocuments();
  delete missingModel['graded_results.json'].judge_model;
  await assert.rejects(readEvaluationFolder(folder(missingModel), 'clarification_cases'), /缺少判分模型或提示词/);
  const missingPrompt = clarificationDocuments();
  missingPrompt['graded_results.json'].judge_prompt = null;
  await assert.rejects(readEvaluationFolder(folder(missingPrompt), 'clarification_cases'), /缺少判分模型或提示词/);
  const differentJudge = clarificationDocuments();
  differentJudge['metrics.json'].judge_model = 'different-judge';
  await assert.rejects(readEvaluationFolder(folder(differentJudge), 'clarification_cases'), /判分模型不一致/);
  const badReply = clarificationDocuments();
  badReply['graded_results.json'].results[0].steps[0].judge_response = {};
  await assert.rejects(readEvaluationFolder(folder(badReply), 'clarification_cases'), /原始回复必须是字符串或 null/);
});

test('追问项目不混入其他用例集，且不能遗漏多步记录或缺少必问项', async () => {
  await assert.rejects(readEvaluationFolder(folder(clarificationDocuments()), 'basic_extraction_cases'), /请选择对应的运行文件夹/);
  const wrongLayer = clarificationDocuments();
  wrongLayer['results.json'].dataset.cases[0].steps.push(wrongLayer['results.json'].dataset.cases[0].steps[0]);
  wrongLayer['graded_results.json'].results[0].max_score = 2;
  await assert.rejects(readEvaluationFolder(folder(wrongLayer), 'clarification_cases'), /用例应只有一步/);
  const missingSlots = clarificationDocuments();
  delete missingSlots['results.json'].dataset.cases[0].steps[0].expected.required_slots;
  await assert.rejects(readEvaluationFolder(folder(missingSlots), 'clarification_cases'), /追问预期缺少有效/);
});
