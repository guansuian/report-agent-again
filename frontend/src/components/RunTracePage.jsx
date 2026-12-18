import { memo, useEffect, useRef, useState } from 'react';
import { Alert, Button, Select } from 'antd';
import { Icon } from '../Icons.jsx';
import { getSpanDetail, listRuns, listRunSpans } from '../api/client.js';
import { formatTime, isActive, STATUS_LABELS } from '../lib/messages.js';
import { buildTimeline, duration, emptyReason, needsRefresh } from '../lib/runTrace.js';
import '../trace.css';

const kinds = { node: '节点', middleware: '中间件', llm: '模型', tool: '工具', memory: '后台记忆' };
const symbols = { success: '✓', running: '◷', error: '!', interrupted: 'Ⅱ' };
const statusText = status => status === 'running' ? '运行中' : STATUS_LABELS[status];

function Timeline({ rows, range, selected, onSelect }) {
  return <section className="trace-tree" aria-label="执行时间线">
    <div className="trace-lineup">
      <h2>执行时间线</h2>
      <div className="trace-legend">{Object.entries(kinds).map(([type, name]) =>
        <span key={type} data-kind={type}><i />{name}</span>)}</div>
    </div>
    <div className="trace-row trace-axis">
      <span>执行步骤</span>
      <div>{[0, 1, 2, 3, 4].map(i => <span key={i} style={{ left: i * 25 + '%' }}>{i ? duration(range * i / 4) : '0'}</span>)}</div>
      <span>耗时</span>
    </div>
    <div className="trace-scroll">
      {rows.map(span => {
        const running = span.status === 'running';
        const label = statusText(span.status);
        const time = duration(span.elapsed);
        return <button type="button" key={span.span_id} className="trace-row"
          data-kind={span.span_type} aria-pressed={span.span_id === selected.span_id}
          title={span.name + ' · ' + label} onClick={() => onSelect(span.span_id)}>
          <span className="trace-name" style={{ '--depth': span.depth }}>
            <b className={span.status} aria-label={label}>{symbols[span.status]}</b>
            <span>{span.label}</span>
          </span>
          <span className="trace-track" aria-hidden="true">
            <i className={span.status} style={{ left: (100 * span.offset / range) + '%', width: (100 * span.elapsed / range) + '%' }} />
          </span>
          <span>{running ? '≈ ' : ''}{time}</span>
        </button>;
      })}
    </div>
    <div className="trace-note">同步子步骤已计入父节点耗时。后台记忆可能在回答结束后完成。</div>
  </section>;
}

// 计时每秒更新，完整消息只在内容变化时重新格式化。
const TraceValue = memo(function TraceValue({ value }) {
  return <pre>{JSON.stringify(value, null, 2)}</pre>;
});

function SpanDetail({ runId, userId, span }) {
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  // 切换步骤或步骤结束时重新读取。时间线轮询不重复下载输入输出。
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    async function load() {
      try {
        const result = await getSpanDetail(runId, span.span_id, userId, controller.signal);
        if (!controller.signal.aborted) setDetail(result);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure.message);
      }
    }
    void load();
    return () => controller.abort();
  }, [runId, userId, span.span_id, span.status, retry]);

  const meta = span.metadata;
  const running = span.status === 'running';
  const summary = span.children.find(child => child.span_type === 'llm');
  const showRatio = meta.compressed && summary?.duration_ms != null && span.duration_ms > 0;
  return <section className="trace-detail" aria-label="节点详情">
    <div className="trace-lineup"><h2>{span.label}</h2><span className={'status-badge ' + span.status}>{statusText(span.status)}</span></div>
    <div className="trace-code">{span.name}</div>
    <div className="trace-duration"><strong>{running ? '约 ' : ''}{duration(span.elapsed)}</strong>开始于 +{duration(span.offset)}</div>
    {meta.compressed != null && <p>{meta.compressed ? '已压缩' : '未压缩'} · 消息 {meta.before_message_count} → {meta.after_message_count} 条</p>}
    {showRatio && <p className="trace-ratio">其中摘要模型耗时 {duration(summary.duration_ms)}，占 {Math.round(100 * summary.duration_ms / span.duration_ms)}%。</p>}
    {meta.first_token_ms != null && <p>首个 Token 用时 {duration(meta.first_token_ms)}</p>}
    {error ? <Alert type="error" title={error} action={<Button onClick={() => setRetry(retry + 1)}>重试</Button>} /> :
      !detail ? <p role="status">读取节点详情…</p> : <>
        {detail.error && <Alert type="error" title="异常信息" description={detail.error} />}
        <h3>输入</h3><TraceValue value={detail.inputs} />
        <h3>输出</h3>{running ? <pre>等待节点完成…</pre> : <TraceValue value={detail.outputs} />}
      </>}
    <details>
      <summary>时间与节点信息</summary>
      <div>开始时间　{formatTime(span.start_time)}</div>
      <div>结束时间　{formatTime(span.end_time)}</div>
      <div>节点 ID　{span.span_id}</div>
      <div>父节点 ID　{span.parent_span_id || '—'}</div>
      {Object.keys(meta).length > 0 && <pre>{JSON.stringify(meta, null, 2)}</pre>}
    </details>
  </section>;
}

export default function RunTracePage({ runId, userId, onBack, onLogout }) {
  const [data, setData] = useState(null);
  const [runs, setRuns] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [error, setError] = useState('');
  const [version, setVersion] = useState(0);
  const back = useRef(null);
  useEffect(() => { back.current.focus(); }, []);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    let wasActive = false;
    setError('');
    async function refresh() {
      try {
        const next = await listRunSpans(runId, userId, controller.signal);
        if (controller.signal.aborted) return;
        setData(next);
        // 刚结束时再确认一次，确保能接到刚提交的后台记忆任务。
        if (needsRefresh(next) || wasActive) timer = setTimeout(refresh, 1000);
        wasActive = isActive(next.run.status) && next.run.tracing_enabled;
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure.message);
      }
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [runId, userId, version]);

  const threadId = data?.run.thread_id;
  useEffect(() => {
    if (!threadId) return;
    const controller = new AbortController();
    async function loadRuns() {
      try {
        const records = await listRuns(threadId, userId, controller.signal);
        if (!controller.signal.aborted) setRuns(records);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure.message);
      }
    }
    void loadRuns();
    return () => controller.abort();
  }, [threadId, userId, version]);

  const run = data?.run;
  const { rows, range } = buildTimeline(data?.spans || [], data?.server_time);
  const root = rows.find(span => span.span_type === 'agent');
  const selected = rows.find(span => span.span_id === selectedId) || rows[0];
  const completed = rows.filter(span => span.status !== 'running').length;
  const writingMemory = rows.some(span => span.span_type === 'memory' && span.status === 'running');
  const empty = data && emptyReason(data);
  const options = runs.map((item, index) => ({
    value: item.run_id,
    label: '第 ' + (runs.length - index) + ' 次运行 · ' + formatTime(item.created_at) + (item.tracing_enabled ? '' : ' · 未追踪'),
  }));

  return <div className="run-usage-page trace-page">
    <header className="usage-topbar">
      <div><button ref={back} className="usage-back" onClick={onBack}><Icon name="arrow-left" />返回</button><strong>报表助手　/　任务记录　/　链路追踪</strong></div>
      <div><span className="usage-user">{userId}</span><button className="text-button" onClick={onLogout}>退出登录</button></div>
    </header>
    <main className="usage-page-content">
      <div className="usage-page-heading">
        <div>
          <h1>{root?.question || '链路追踪'}</h1>
          {run && <p aria-live="polite">{statusText(run.status)}
            {root?.duration_ms != null && ' · ' + duration(root.duration_ms)}
            {rows.length > 0 && ' · 已结束 ' + completed + ' / ' + rows.length + ' 个步骤'}
            {writingMemory && ' · 正在写入长期记忆'}
            {needsRefresh(data) && !error && ' · 自动刷新中'}</p>}
          <p>运行 ID　{runId}</p>
        </div>
        <div className="trace-controls">
          {options.length > 0 && <Select aria-label="切换运行" value={runId} options={options}
            onChange={id => { window.location.hash = '/runs/' + encodeURIComponent(id) + '/trace'; }} />}
          <Button onClick={() => setVersion(version + 1)} icon={<Icon name="refresh" />}>刷新</Button>
        </div>
      </div>
      {error && <Alert type="error" title="查询失败，请刷新重试" description={error} />}
      {run?.error && <Alert type="error" title="运行异常" description={run.error} />}
      {!data && !error && <div className="usage-page-loading" role="status">读取追踪记录…</div>}
      {empty && <div className="trace-empty" role="status">{empty}</div>}
      {selected && <div className="trace-panel">
        <Timeline rows={rows} range={range} selected={selected} onSelect={setSelectedId} />
        <SpanDetail key={selected.span_id + selected.status} runId={runId} userId={userId} span={selected} />
      </div>}
    </main>
  </div>;
}
