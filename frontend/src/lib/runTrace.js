import { isActive } from './messages.js';

const names = {
  model: '模型节点',
  tools: '工具节点',
  'DynamicContextMiddleware.before_agent': '读取记忆与注入日期',
  'ArtifactCaptureMiddleware.before_model': '登记工具产物',
  'TokenUsageMiddleware.after_model': '记录 Token 用量',
  'MemoryMiddleware.after_agent': '提交记忆任务',
  'ClarificationMiddleware.after_model': '筛选澄清工具',
  ClarificationMiddleware: '检查澄清拦截',
  DurableContextMiddleware: '注入历史摘要',
  ToolErrorHandlingMiddleware: '工具异常处理',
  'memory.add': '写入长期记忆',
  device_overview: '设备概览',
};

export function spanLabel(span, parent) {
  if (span.span_type === 'agent') return '报表助手';
  if (span.span_type === 'llm') {
    return parent?.name === 'SummarizationMiddleware.before_model' ? '摘要模型' : '调用大模型';
  }
  if (span.name === 'SummarizationMiddleware.before_model') {
    if (span.metadata.compressed === false) return '跳过上下文压缩';
    return span.metadata.compressed ? '压缩上下文' : '检查上下文压缩';
  }
  return Object.hasOwn(names, span.name) ? names[span.name] : span.name;
}

export function duration(ms) {
  if (ms == null) return '—';
  if (ms >= 1000) return (ms / 1000).toFixed(2) + ' s';
  if (ms > 0 && ms < 0.01) return '<0.01 ms';
  return Number(ms.toFixed(2)) + ' ms';
}

export function needsRefresh({ run, spans }) {
  // 回答已经结束时，后台记忆可能还在写入。
  return run.tracing_enabled && (isActive(run.status) || spans.some(span => span.status === 'running'));
}

export function emptyReason({ run, spans }) {
  if (!run.tracing_enabled) return '本次运行未开启链路追踪';
  if (spans.length) return '';
  return isActive(run.status) ? '等待追踪数据…' : '本次运行暂无追踪数据';
}

export function buildTimeline(spans, serverTime) {
  if (!spans.length) return { rows: [], range: 0 };
  // 接口按开始时间返回。先建索引，再挂子节点，同名并行调用也各有一行。
  const byId = new Map();
  for (const span of spans) {
    byId.set(span.span_id, { ...span, children: [] });
  }
  const roots = [];
  for (const span of byId.values()) {
    const parent = byId.get(span.parent_span_id);
    span.label = spanLabel(span, parent);
    if (parent) parent.children.push(span);
    else roots.push(span);
  }

  const origin = Date.parse(spans[0].start_time);
  const rows = [];
  let range = 1;
  function visit(span, depth) {
    const start = Date.parse(span.start_time);
    span.depth = depth;
    span.offset = start - origin;
    // 中断且无结束时间的步骤只标起点，不推算耗时。
    span.elapsed = span.status === 'running' ? Math.max(0, Date.parse(serverTime) - start) : span.duration_ms;
    range = Math.max(range, span.offset + (span.elapsed ?? 0));
    rows.push(span);
    for (const child of span.children) visit(child, depth + 1);
  }
  for (const root of roots) visit(root, 0);
  return { rows, range };
}
