import test from 'node:test';
import assert from 'node:assert/strict';
import { buildTimeline, duration, needsRefresh, emptyReason } from '../src/lib/runTrace.js';
import { listRunSpans, getSpanDetail } from '../src/api/client.js';

const at = ms => new Date(ms).toISOString();
const run = { status: 'success', tracing_enabled: true };
const step = (id, parent, start, elapsed) => ({
  span_id: id, parent_span_id: parent, start_time: at(start), duration_ms: elapsed,
  status: 'success', span_type: 'tool', name: 'device_overview', metadata: {},
});

test('并行同名节点按 ID 挂载，后台记忆超出主图时仍显示完整时间线', () => {
  const input = [
    step('root', null, 0, 500), step('a', 'root', 10, 350), step('b', 'root', 20, 300),
    step('c', 'a', 30, 10), step('d', 'b', 40, 10),
    { ...step('m', 'root', 480, null), span_type: 'memory', status: 'running' },
  ];
  const { rows, range } = buildTimeline(input, at(750));
  assert.deepEqual(rows.map(row => row.span_id), ['root', 'a', 'c', 'b', 'd', 'm']);
  assert.deepEqual(rows.map(row => row.depth), [0, 1, 2, 1, 2, 1]);
  assert.equal(rows.at(-1).elapsed, 270);
  assert.equal(range, 750);
  assert.equal(needsRefresh({ run, spans: rows }), true);
  assert.equal(needsRefresh({ run, spans: rows.slice(0, -1) }), false);
});

test('中断没有耗时，缺失父节点时仍能查看已保存内容', () => {
  const broken = { ...step('a', 'missing', 0, null), status: 'interrupted' };
  const { rows } = buildTimeline([broken], at(1000));
  assert.equal(rows[0].depth, 0);
  assert.equal(duration(rows[0].elapsed), '—');
  assert.equal(duration(0.001), '<0.01 ms');
  assert.equal(duration(1680), '1.68 s');
});

test('区分压缩、跳过和摘要模型', () => {
  const summary = { ...step('s', null, 0, 200), name: 'SummarizationMiddleware.before_model', span_type: 'middleware', metadata: { compressed: true } };
  const model = { ...step('m', 's', 1, 180), span_type: 'llm' };
  assert.deepEqual(buildTimeline([summary, model], at(300)).rows.map(row => row.label), ['压缩上下文', '摘要模型']);
  summary.metadata.compressed = false;
  assert.equal(buildTimeline([summary], at(300)).rows[0].label, '跳过上下文压缩');
});

test('关闭、等待和运行结束后无数据分别提示，只有开启且有任务时轮询', () => {
  const pending = { run: { ...run, status: 'pending' }, spans: [] };
  const off = { run: { ...pending.run, tracing_enabled: false }, spans: [] };
  assert.match(emptyReason(off), /未开启/);
  assert.match(emptyReason(pending), /等待/);
  assert.match(emptyReason({ run, spans: [] }), /暂无/);
  assert.equal(needsRefresh(off), false);
  assert.equal(needsRefresh(pending), true);
  assert.equal(needsRefresh({ run, spans: [] }), false);
});

test('摘要和完整输入输出分开请求，查询均携带当前用户', async t => {
  const paths = [];
  t.mock.method(globalThis, 'fetch', async path => { paths.push(path); return Response.json({}); });
  assert.throws(() => listRunSpans('r1', ' '), /用户 ID/);
  await listRunSpans('r1', 'a&b');
  await getSpanDetail('r1', 'x', 'a&b');
  assert.deepEqual(paths, ['/api/runs/r1/spans?user_id=a%26b', '/api/runs/r1/spans/x?user_id=a%26b']);
});
