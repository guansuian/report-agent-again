export const EVALUATION_FILES = ['results.json', 'graded_results.json', 'metrics.json'];
export const EVALUATION_PROJECTS = [
  { key: 'base_cases', kind: 'intent', label: '基础工具覆盖', datasetName: '意图与行动决策评测集-基础工具覆盖' },
  { key: 'contrast_cases', kind: 'intent', label: '易混淆意图对照', datasetName: '意图与行动决策评测集-易混淆意图对照' },
  { key: 'action_cases', kind: 'intent', label: '行动决策', datasetName: '意图与行动决策评测集-行动决策' },
  { key: 'context_cases', kind: 'intent', label: '多轮意图', datasetName: '意图与行动决策评测集-多轮意图' },
  { key: 'basic_extraction_cases', kind: 'slots', label: '基础参数提取', datasetName: '基础参数提取评测集' },
  { key: 'clarification_cases', kind: 'slots', label: '追问参数合理性', datasetName: '追问参数合理性评测集' },
];

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

// 只读取用户选中的一次运行，不访问本机绝对路径，也不向服务器上传。
export async function readEvaluationFolder(fileList, projectKey) {
  const project = EVALUATION_PROJECTS.find(item => item.key === projectKey);
  if (!project) throw new Error('请选择要查看的评测项目。');
  const files = Array.from(fileList);
  const folders = new Set(files.map(file => file.webkitRelativePath.split('/')[0]));
  if (!files.length || folders.size !== 1) {
    throw new Error('请选择一次评测运行的文件夹。');
  }
  const folderName = [...folders][0];
  const requiredFiles = EVALUATION_FILES.map(name => files.find(file => file.webkitRelativePath === `${folderName}/${name}`));
  const missing = EVALUATION_FILES.filter((_name, index) => !requiredFiles[index]);
  if (missing.length) {
    throw new Error(`文件夹缺少：${missing.join('、')}。请选择直接包含这三个文件的一次运行文件夹。`);
  }

  const documents = await Promise.all(requiredFiles.map(async file => {
    try {
      const text = await file.text();
      return JSON.parse(text);
    } catch {
      throw new Error(`无法读取 ${file.name}，请确认它是有效的 JSON 文件。`);
    }
  }));
  const [run, grades, metrics] = documents;
  if (project.kind === 'slots') {
    return readSlotEvaluation(folderName, run, grades, metrics, project);
  }
  if (!isObject(run) || run.mode !== 'first_decision' || !Array.isArray(run.results)) {
    throw new Error('results.json 必须是意图与行动决策执行器生成的首次决策结果。');
  }
  if (run.dataset_name !== project.datasetName) {
    const actualProject = EVALUATION_PROJECTS.find(item => item.datasetName === run.dataset_name);
    throw new Error(`当前选择“${project.label}”，文件属于“${actualProject?.label || run.dataset_name}”。请先选择对应的评测项目，再导入文件夹。`);
  }
  if (!Array.isArray(grades)) {
    throw new Error('graded_results.json 必须是判分记录列表。');
  }

  // 用 ID 关联两份文件，避免文件中的排列顺序影响用例与判分的对应关系。
  const gradesById = new Map();
  const counts = { pass: 0, fail: 0, not_evaluable: 0 };
  for (const grade of grades) {
    if (!isObject(grade) || typeof grade.id !== 'string' || !grade.id.trim() || gradesById.has(grade.id)) {
      throw new Error('graded_results.json 的用例 ID 必须非空且不能重复。');
    }
    if (!Object.hasOwn(counts, grade.verdict) || !Array.isArray(grade.reasons) || !grade.reasons.length
      || grade.reasons.some(reason => typeof reason !== 'string')
      || !Array.isArray(grade.actual_tools) || grade.actual_tools.some(name => typeof name !== 'string')) {
      throw new Error(`${grade.id} 的判分记录格式不正确，请检查 verdict、reasons 和 actual_tools。`);
    }
    gradesById.set(grade.id, grade);
    counts[grade.verdict] += 1;
  }

  const seen = new Set();
  const cases = run.results.map(record => {
    if (!isObject(record) || typeof record.id !== 'string' || !record.id.trim() || seen.has(record.id)) {
      throw new Error('results.json 的用例 ID 必须非空且不能重复。');
    }
    if (typeof record.input !== 'string' || !isObject(record.expected)) {
      throw new Error(`${record.id} 缺少问题或期望信息。`);
    }
    const grade = gradesById.get(record.id);
    if (!grade) throw new Error(`graded_results.json 缺少 ${record.id} 的判分记录。`);
    seen.add(record.id);
    return { ...record, grade };
  });
  if (seen.size !== gradesById.size) {
    throw new Error('结果与判分的用例 ID 不一致，请选择同一次运行的三个文件。');
  }

  if (!isObject(metrics) || metrics.total_cases !== cases.length
    || metrics.passed !== counts.pass || metrics.failed !== counts.fail || metrics.not_evaluable !== counts.not_evaluable) {
    throw new Error('metrics.json 的用例数量与判分记录不一致，请确认三个文件来自同一次运行。');
  }
  for (const key of ['accuracy_percent', 'evaluable_coverage_percent']) {
    const value = metrics[key];
    if (value !== null && (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 100)) {
      throw new Error(`metrics.json 的 ${key} 必须是 0 到 100 的数字，或 null。`);
    }
  }
  // 仅展示已有判分和汇总文件，不在前端执行评测或重新判分。
  return { folderName, kind: 'intent', run, metrics, cases };
}

function indexRecords(records, key, label) {
  if (!Array.isArray(records)) throw new Error(`${label}必须是列表。`);
  const indexed = new Map();
  for (const record of records) {
    const value = record?.[key];
    const valid = key === 'step' ? Number.isInteger(value) && value > 0 : typeof value === 'string' && value.trim();
    if (!isObject(record) || !valid || indexed.has(value)) {
      throw new Error(`${label}的${key === 'step' ? '步骤序号' : '用例 ID'}必须有效且不能重复。`);
    }
    indexed.set(value, record);
  }
  return indexed;
}

function readSlotEvaluation(folderName, run, grades, metrics, project) {
  if (!isObject(run) || run.mode !== 'multi_step_slots' || !isObject(run.dataset)) {
    throw new Error('请选择槽位评测执行器生成的运行文件夹。');
  }
  if (run.dataset.name !== project.datasetName) {
    throw new Error(`当前选择“${project.label}”，文件中的用例集为“${run.dataset.name}”。请选择对应的运行文件夹。`);
  }
  if (!isObject(grades) || !isObject(metrics)) throw new Error('槽位判分和指标文件必须是 JSON 对象。');
  if (grades.model !== run.model || grades.version !== run.version
    || metrics.model !== run.model || metrics.version !== run.version) {
    throw new Error('三个文件的模型或版本不一致，请选择同一次运行的文件夹。');
  }
  if (project.key === 'clarification_cases') {
    if (typeof grades.judge_model !== 'string' || !grades.judge_model.trim()
      || !isObject(grades.judge_prompt) || typeof grades.judge_prompt.path !== 'string'
      || typeof grades.judge_prompt.content !== 'string' || !grades.judge_prompt.content.trim()) {
      throw new Error('判分文件缺少判分模型或提示词，请选择使用模型判分生成的运行文件夹。');
    }
    if (metrics.judge_model !== grades.judge_model) {
      throw new Error('判分文件与汇总文件的判分模型不一致，请重新汇总本次结果。');
    }
  }
  const specifications = indexRecords(run.dataset.cases, 'id', '用例集');
  const records = indexRecords(run.results, 'id', '原始结果');
  const gradesById = indexRecords(grades.results, 'id', '判分结果');
  if (records.size !== specifications.size || gradesById.size !== specifications.size) {
    throw new Error('用例集、原始结果和判分的用例数量不一致。');
  }
  const counts = { pass: 0, fail: 0, not_evaluable: 0 };
  let totalScore = 0;
  let evaluableMaxScore = 0;
  const cases = [];
  for (const [id, specification] of specifications) {
    const record = records.get(id);
    const grade = gradesById.get(id);
    if (!record || !grade) throw new Error(`${id} 的原始结果或判分缺失。`);
    if (!Array.isArray(specification.steps) || !specification.steps.length
      || !Object.hasOwn(counts, grade.verdict) || grade.max_score !== specification.steps.length) {
      throw new Error(`${id} 的步骤或整题判分格式不正确。`);
    }
    if (project.key === 'clarification_cases' && specification.steps.length !== 1) {
      throw new Error(`${id} 的追问合理性用例应只有一步，请选择第三层的评测结果。`);
    }
    const evaluable = grade.verdict !== 'not_evaluable';
    if (evaluable ? !Number.isInteger(grade.score) || grade.score < 0 || grade.score > grade.max_score : grade.score !== null) {
      throw new Error(`${id} 的整题得分不正确。`);
    }
    if (evaluable && (grade.verdict === 'pass') !== (grade.score === grade.max_score)) {
      throw new Error(`${id} 的整题得分与判分不一致。`);
    }
    const rawSteps = indexRecords(record.steps, 'step', `${id} 原始步骤`);
    const gradedSteps = indexRecords(grade.steps, 'step', `${id} 判分步骤`);
    if (rawSteps.size !== specification.steps.length || gradedSteps.size !== specification.steps.length) {
      throw new Error(`${id} 的步骤记录数量不一致。`);
    }
    const steps = specification.steps.map((step, index) => {
      const number = index + 1;
      const raw = rawSteps.get(number);
      const scored = gradedSteps.get(number);
      if (!raw || !scored || typeof step.input !== 'string' || raw.input !== step.input || !isObject(step.expected)) {
        throw new Error(`${id} 第${number}步的用户输入、预期或步骤序号不一致。`);
      }
      if (project.key === 'clarification_cases' && (step.expected.action !== 'clarification'
        || !Array.isArray(step.expected.required_slots) || !step.expected.required_slots.length
        || step.expected.required_slots.some(name => typeof name !== 'string')
        || (step.expected.forbidden_slots !== undefined && (!Array.isArray(step.expected.forbidden_slots)
          || step.expected.forbidden_slots.some(name => typeof name !== 'string'))))) {
        throw new Error(`${id} 的追问预期缺少有效的应补问信息。`);
      }
      if (!['pass', 'fail', 'not_run', 'not_evaluable'].includes(scored.verdict)
        || !Array.isArray(scored.reasons) || !scored.reasons.length
        || scored.reasons.some(reason => typeof reason !== 'string')) {
        throw new Error(`${id} 第${number}步的判分格式不正确。`);
      }
      const expectedScore = scored.verdict === 'pass' ? 1 : scored.verdict === 'fail' ? 0 : null;
      if (scored.score !== expectedScore) throw new Error(`${id} 第${number}步的得分与判分不一致。`);
      if (Object.hasOwn(scored, 'judge_response') && scored.judge_response !== null && typeof scored.judge_response !== 'string') {
        throw new Error(`${id} 第${number}步的判分模型原始回复必须是字符串或 null。`);
      }
      if (raw.actual != null && (!isObject(raw.actual) || !Array.isArray(raw.actual.tool_calls)
        || raw.actual.tool_calls.some(call => !isObject(call) || typeof call.name !== 'string'))) {
        throw new Error(`${id} 第${number}步的工具调用记录格式不正确。`);
      }
      return { ...raw, expected: step.expected, grade: scored };
    });
    counts[grade.verdict] += 1;
    if (evaluable) {
      totalScore += grade.score;
      evaluableMaxScore += grade.max_score;
    }
    cases.push({ ...record, steps, grade });
  }
  if (metrics.total_cases !== cases.length || metrics.passed !== counts.pass
    || metrics.failed !== counts.fail || metrics.not_evaluable !== counts.not_evaluable
    || metrics.evaluable_cases !== counts.pass + counts.fail
    || metrics.total_score !== totalScore || metrics.evaluable_max_score !== evaluableMaxScore) {
    throw new Error('metrics.json 的题数或得分与判分不一致，请重新运行槽位汇总脚本。');
  }
  for (const key of ['score_rate_percent', 'evaluable_coverage_percent']) {
    const value = metrics[key];
    if (value !== null && (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 100)) {
      throw new Error(`metrics.json 的 ${key} 必须是 0 到 100 的数字，或 null。`);
    }
  }
  return { folderName, kind: 'slots', projectKey: project.key, run, grading: grades, metrics, cases };
}
