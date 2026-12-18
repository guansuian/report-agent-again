import { useCallback, useEffect, useRef, useState } from 'react';
import { getRun, listRuns } from '../api/client.js';
import { formatTime, isActive, STATUS_LABELS } from '../lib/messages.js';
import { Icon } from '../Icons.jsx';

export function RunHistory({ threadId, userId }) {
  const [runs, setRuns] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [detail, setDetail] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const detailVersion = useRef(0);
  const load = useCallback(async (signal) => {
    setLoading(true); setError('');
    try { setRuns(await listRuns(threadId, userId, signal)); }
    catch (error) { if (error.name !== 'AbortError') setError(error.message); }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [threadId, userId]);
  useEffect(() => { const controller = new AbortController(); void load(controller.signal); return () => { controller.abort(); detailVersion.current++; }; }, [load]);
  async function select(runId) {
    const version = ++detailVersion.current;
    setDetailLoading(true); setError(''); setDetail(null);
    try { const run = await getRun(runId, userId); if (version === detailVersion.current) setDetail(run); }
    catch (error) { if (version === detailVersion.current) setError(error.message); }
    finally { if (version === detailVersion.current) setDetailLoading(false); }
  }
  return <div className="run-history">
    <div className="run-history-heading"><p>当前会话最近 50 次运行</p><button className="text-button" disabled={loading} onClick={() => void load()}><Icon name="refresh" />刷新记录</button></div>
    {error && <p className="error-text" role="alert">{error}</p>}
    {loading ? <p className="empty-state">正在读取任务记录…</p> : !runs.length ? <p className="empty-state">还没有任务。发送第一条消息后，记录会显示在这里。</p> :
      <div className="run-list">{runs.map((run, index) => <div className="run-history-item" key={run.run_id}>
        <button className={`run-row${detail?.run_id === run.run_id ? ' selected' : ''}`} onClick={() => void select(run.run_id)}>
          <span><strong>第 {runs.length - index} 次运行</strong><small>{formatTime(run.created_at)}</small></span>
          <span className={`status-badge ${run.status}`}>{STATUS_LABELS[run.status] || run.status}</span><Icon name="arrow" />
        </button>
        <a className="text-button" href={`#/runs/${encodeURIComponent(run.run_id)}/trace`}>链路追踪</a>
      </div>)}</div>}
    {detailLoading && <p className="empty-state">正在读取运行详情…</p>}
    {detail && <section className="run-detail" aria-label="运行详情"><h3>运行详情</h3><dl><dt>状态</dt><dd>{STATUS_LABELS[detail.status] || detail.status}</dd><dt>创建时间</dt><dd>{formatTime(detail.created_at)}</dd><dt>更新时间</dt><dd>{formatTime(detail.updated_at)}</dd><dt>运行 ID</dt><dd className="identifier">{detail.run_id}</dd><dt>会话 ID</dt><dd className="identifier">{detail.thread_id}</dd></dl><div className="run-token-heading"><h3>本次运行用量</h3>{isActive(detail.status) && <span className="status-badge running">统计中</span>}</div><dl className="run-token-details"><dt>输入 Token</dt><dd>{detail.total_input_tokens?.toLocaleString('zh-CN') ?? '—'}</dd><dt>输出 Token</dt><dd>{detail.total_output_tokens?.toLocaleString('zh-CN') ?? '—'}</dd><dt>总 Token</dt><dd>{detail.total_tokens?.toLocaleString('zh-CN') ?? '—'}</dd><dt>模型调用</dt><dd>{detail.llm_call_count?.toLocaleString('zh-CN') ?? '—'} 次</dd></dl>{isActive(detail.status) && <p className="dialog-note">运行结束后，点击刷新记录并重新打开本次运行，可查看最终用量。</p>}{detail.error && <p className="error-text">{detail.error}</p>}</section>}
  </div>;
}
