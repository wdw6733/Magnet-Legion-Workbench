import { useEffect, useState, type ReactNode } from 'react';
import { api, fileUrl, type Adapter, type Agent, type AgentStat, type Skill, type Attachment, type Channel, type Task, type TaskStatus } from './api';

export const ADAPTER_LABEL: Record<Adapter, string> = {
  openai_compatible: 'OpenAI兼容 API（对话）',
  openai_video: '视频生成 API',
  openai_image: '生图 API',
  code_render: '代码渲染 API（写脚本+渲染MP4）',
  muse_relay: '智能体 中转站工人',
  launcher_bridge: 'PC 启动器拉取桥',
  webhook_service: 'Webhook 服务',
  container_agent: '容器智能体（常开，有手脚）',
  muse_network: 'Muse 互联工人（PMO 网关转发）',
  mock: 'Mock 联调',
};

export const CONFIG_TEMPLATE: Record<Adapter, string> = {
  openai_compatible: '{\n  "base_url": "http://<服务器地址>:xxxx/v1",\n  "model": "example-model",\n  "secret_ref": "API_GATEWAY_KEY"\n}',
  openai_video: '{}',
  openai_image: '{}',
  code_render: '{}',
  muse_relay: '{\n  "relay_url": "http://<服务器地址>:<端口>",\n  "worker": "worker-1",\n  "scope": "video",\n  "secret_ref": "RELAY_LEADER_TOKEN"\n}',
  launcher_bridge: '{\n  "bridge_url": "http://<服务器地址>:<端口>",\n  "account": "account-1",\n  "secret_ref": "BRIDGE_TOKEN"\n}',
  webhook_service: '{\n  "webhook_url": "http://<服务器地址>:xxxx/hook",\n  "secret_ref": "WEBHOOK_SECRET"\n}',
  container_agent: '{\n  "webhook_url": "http://<服务器地址>:8932/hook"\n}',
  muse_network: '{}',
  mock: '{}',
};

const AVATAR_COLORS = ['#22d3ee', '#a78bfa', '#34d399', '#fbbf24', '#f472b6', '#60a5fa', '#fb923c', '#2dd4bf'];

export function colorFor(name: string): string {
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return AVATAR_COLORS[h % AVATAR_COLORS.length];
}

export function Avatar({ name, size = 34 }: { name: string; size?: number }) {
  const c = colorFor(name || '?');
  return (
    <div
      className="avatar"
      style={{ width: size, height: size, background: `${c}26`, color: c, borderColor: `${c}55`, fontSize: size * 0.42 }}
    >
      {(name || '?').slice(0, 1).toUpperCase()}
    </div>
  );
}

export function healthDot(agent: Agent): { cls: string; label: string } {
  if (!agent.enabled) return { cls: 'dot-off', label: '已停用' };
  // 诚实状态：以后端 presence 为准，online 只认新鲜心跳
  switch (agent.presence) {
    case 'online': return { cls: 'dot-on', label: '在线' };
    case 'network_standby': return { cls: 'dot-network', label: '互联待命' };
    case 'stale': return { cls: 'dot-unknown', label: '心跳过期' };
    case 'offline': return { cls: 'dot-err', label: '离线' };
    case 'unknown': return { cls: 'dot-unknown', label: '无心跳' };
    default: break;
  }
  if (agent.adapter === 'muse_network') return { cls: 'dot-network', label: '互联待命' };
  return { cls: 'dot-unknown', label: '无心跳' };
}

export function fmtWait(seconds?: number | null): string {
  if (seconds == null) return '';
  if (seconds < 60) return `${seconds}秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}分钟`;
  if (seconds < 86400) return `${(seconds / 3600).toFixed(1)}小时`;
  return `${(seconds / 86400).toFixed(1)}天`;
}

export const STATUS_META: Record<TaskStatus, { label: string; cls: string }> = {
  pending_approval: { label: '待审批', cls: 'st-approval' },
  queued: { label: '排队中', cls: 'st-queued' },
  claimed: { label: '已认领', cls: 'st-claimed' },
  awaiting_pmo: { label: '待PMO互联转发', cls: 'st-claimed' },
  running: { label: '执行中', cls: 'st-running' },
  review: { label: '待验收', cls: 'st-review' },
  done: { label: '已完成', cls: 'st-done' },
  blocked: { label: '已阻塞', cls: 'st-blocked' },
  failed: { label: '失败', cls: 'st-failed' },
  cancelled: { label: '已取消', cls: 'st-cancelled' },
};

export function fmtTime(iso?: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const hm = d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
  return sameDay ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}


export function quotaText(q: AgentStat['quota']): string {
  if (q == null) return '—';
  if (typeof q !== 'object') return String(q);
  const parts: string[] = [];
  if (q.quota_weekly != null) parts.push(`周 ${String(q.quota_weekly)}`);
  if (q.quota_extra != null) parts.push(`永久 ${String(q.quota_extra)}`);
  if (parts.length) return parts.join(' · ');
  const rest = Object.entries(q)
    .filter(([k]) => !['last_seen', 'enabled'].includes(k))
    .slice(0, 3).map(([k, v]) => `${k} ${String(v)}`);
  return rest.length ? rest.join(' · ') : '—';
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const fn = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', fn);
    return () => window.removeEventListener('keydown', fn);
  }, [onClose]);
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className={`modal ${wide ? 'modal-wide' : ''}`} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <span>{title}</span>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">✕</button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}


/* ---------------- Markdown 渲染（无依赖） ---------------- */

function mdInline(text: string, keyBase: string): ReactNode[] {
  const parts: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|__[^_]+__|`[^`]+`|\[[^\]]+\]\([^)\s]+\)|\*[^*\n]+\*)/g;
  let last = 0; let m: RegExpExecArray | null; let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    const tok = m[0]; const k = `${keyBase}-${i++}`;
    if (tok.startsWith('**') || tok.startsWith('__')) parts.push(<strong key={k}>{tok.slice(2, -2)}</strong>);
    else if (tok.startsWith('`')) parts.push(<code key={k} className="md-code">{tok.slice(1, -1)}</code>);
    else if (tok.startsWith('[')) {
      const mm = tok.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/);
      parts.push(mm && /^https?:\/\//.test(mm[2])
        ? <a key={k} href={mm[2]} target="_blank" rel="noreferrer">{mm[1]}</a> : tok);
    } else parts.push(<em key={k}>{tok.slice(1, -1)}</em>);
    last = m.index + tok.length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

export function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const out: ReactNode[] = [];
  let i = 0; let key = 0;
  const cells = (row: string) => row.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^```/.test(line.trim())) {
      const buf: string[] = []; i++;
      while (i < lines.length && !/^```/.test(lines[i].trim())) buf.push(lines[i++]);
      i++;
      out.push(<pre key={key++} className="md-pre">{buf.join('\n')}</pre>);
      continue;
    }
    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      const lvl = Math.min(h[1].length + 2, 6);
      const Tag = `h${lvl}` as 'h3' | 'h4' | 'h5' | 'h6';
      out.push(<Tag key={key++} className="md-h">{mdInline(h[2], `h${key}`)}</Tag>);
      i++; continue;
    }
    if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { out.push(<hr key={key++} className="md-hr" />); i++; continue; }
    // 表格：当前行含 | 且下一行是分隔行
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = cells(line); i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]));
      out.push(
        <div key={key++} className="md-table-wrap"><table className="md-table">
          <thead><tr>{head.map((c, j) => <th key={j}>{mdInline(c, `th${key}-${j}`)}</th>)}</tr></thead>
          <tbody>{rows.map((r, ri) => <tr key={ri}>{head.map((_, j) => <td key={j}>{mdInline(r[j] || '', `td${key}-${ri}-${j}`)}</td>)}</tr>)}</tbody>
        </table></div>);
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line) || /^\s*\d+[.、)]\s+/.test(line)) {
      const ordered = /^\s*\d+[.、)]\s+/.test(line);
      const items: string[] = [];
      while (i < lines.length && (ordered ? /^\s*\d+[.、)]\s+/ : /^\s*[-*+]\s+/).test(lines[i])) {
        items.push(lines[i].replace(/^\s*(?:[-*+]|\d+[.、)])\s+/, '')); i++;
      }
      const List = ordered ? 'ol' : 'ul';
      out.push(<List key={key++} className="md-list">{items.map((it, j) => <li key={j}>{mdInline(it, `li${key}-${j}`)}</li>)}</List>);
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      const buf: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
      out.push(<blockquote key={key++} className="md-quote">{mdInline(buf.join(' '), `q${key}`)}</blockquote>);
      continue;
    }
    const buf = [line.trim()]; i++;
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*[-*+]\s|\s*\d+[.、)]\s|\s*>)/.test(lines[i])
      && !(lines[i].includes('|') && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]))) {
      buf.push(lines[i].trim()); i++;
    }
    out.push(<p key={key++} className="md-p">{mdInline(buf.join(' '), `p${key}`)}</p>);
  }
  return <div className="md">{out}</div>;
}

/* ---------------- 任务卡片 ---------------- */

interface TaskCardProps {
  task: Task;
  agents: Agent[];
  onChanged: () => void;
  notify: (msg: string, isErr?: boolean) => void;
}

export function TaskCard({ task, agents, onChanged, notify }: TaskCardProps) {
  const [expanded, setExpanded] = useState(task.status === 'review' || task.status === 'done');
  const [busy, setBusy] = useState(false);
  const [rerouteOpen, setRerouteOpen] = useState(false);
  const meta = STATUS_META[task.status] || { label: task.status, cls: 'st-queued' };

  async function act(fn: () => Promise<unknown>, okMsg: string) {
    setBusy(true);
    try {
      await fn();
      notify(okMsg);
      onChanged();
    } catch (e) {
      notify(e instanceof Error ? e.message : '操作失败', true);
    } finally {
      setBusy(false);
      setRerouteOpen(false);
    }
  }

  const canReroute = ['queued', 'claimed', 'running', 'blocked', 'failed'].includes(task.status);
  const canCancel = !['done', 'cancelled'].includes(task.status);

  return (
    <div className={`task-card ${meta.cls}-card`}>
      <div className="task-head">
        <span className="task-id">#{task.id}</span>
        <span className={`badge ${meta.cls}`}>{meta.label}</span>
        {task.needs_approval && <span className="badge badge-redline">红线审批</span>}
        <span className="task-title">{task.title}</span>
        <span className="task-time">{fmtTime(task.created_at)}</span>
      </div>
      <div className="task-meta">
        <span>认领者：{task.agent_name || (task.agent_id ? `#${task.agent_id}` : '未认领')}</span>
        {task.assign_mode && <span>方式：{{ auto: '自动认领', mention: '@指派', broadcast: '广播赛马' }[task.assign_mode]}</span>}
        {task.priority != null && task.priority !== '' && <span>优先级：{String(task.priority)}</span>}
        {(task.attempts ?? 0) > 1 && <span>第 {task.attempts} 次尝试</span>}
        {(task.tags || []).map((t) => (
          <span key={t} className="tag-chip">{t}</span>
        ))}
      </div>
      <div className="task-split">
        <div className="task-col">
          <div className="task-col-title">📤 任务</div>
          <div className="task-body">{task.body && task.body !== task.title ? task.body : task.title}</div>
          <AttachmentList items={task.attachments} />
        </div>
        <div className="task-col">
          <div className="task-col-title">📥 回复 / 结果</div>
          {task.error && <div className="task-error">⚠ {task.error}</div>}
          {task.result ? <div className="task-result"><Markdown text={task.result} /></div>
            : !task.error && <div className="task-waiting">{['claimed', 'running'].includes(task.status) ? '执行中…' : '暂无结果'}</div>}
          {task.artifacts && task.artifacts.length > 0 && (
            <div className="task-artifacts">
              {task.artifacts.map((a, i) => a.url && /\.mp4(\?|$)/i.test(a.url) ? (
                <video key={i} className="task-media" src={a.url} controls preload="metadata" />
              ) : a.url && /\.(png|jpe?g|webp|gif)(\?|$)/i.test(a.url) ? (
                <a key={i} href={a.url} target="_blank" rel="noreferrer"><img className="task-media" src={a.url} alt={a.name || '生成图片'} /></a>
              ) : a.url ? (
                <a key={i} href={a.url} target="_blank" rel="noreferrer">📎 {a.name || a.url}</a>
              ) : (
                <span key={i}>📎 {a.name || a.path || '成果文件'}</span>
              ))}
            </div>
          )}
        </div>
      </div>

      {(task.events && task.events.length > 0) && (
        <>
          <button className="link-btn" onClick={() => setExpanded((v) => !v)}>
            {expanded ? '收起过程 ▲' : '展开过程 ▼'}
          </button>
          {expanded && (
            <div className="task-detail">
              {task.events && task.events.length > 0 && (
                <ul className="task-events">
                  {task.events.map((ev, i) => (
                    <li key={ev.id ?? i}>
                      <span className="ev-time">{fmtTime(ev.created_at)}</span>
                      {ev.stage || ev.kind || '进展'}
                      {ev.log || ev.detail ? `：${ev.log || ev.detail}` : ''}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </>
      )}

      <div className="task-actions">
        {task.status === 'pending_approval' && (
          <>
            <button className="btn btn-primary" disabled={busy}
              onClick={() => act(() => api.approve(task.id, window.prompt('批准意见（可空）') || undefined), '已批准，任务开始派发')}>
              ✓ 批准
            </button>
            <button className="btn btn-danger" disabled={busy}
              onClick={() => {
                const opinion = window.prompt('驳回理由');
                if (opinion != null) void act(() => api.reject(task.id, opinion), '已驳回');
              }}>
              ✕ 驳回
            </button>
          </>
        )}
        {task.status === 'review' && (
          <>
            <button className="btn btn-primary" disabled={busy}
              onClick={() => act(() => api.review(task.id, 'accept'), '验收通过')}>
              ✓ 验收通过
            </button>
            <button className="btn btn-warn" disabled={busy}
              onClick={() => {
                const opinion = window.prompt('退回意见（说明哪里不合格）') || undefined;
                void act(() => api.review(task.id, 'return', opinion), '已退回重做');
              }}>
              ↩ 退回
            </button>
          </>
        )}
        {canReroute && (
          <div className="reroute-wrap">
            <button className="btn" disabled={busy} onClick={() => setRerouteOpen((v) => !v)}>⇄ 改派</button>
            {rerouteOpen && (
              <div className="reroute-menu">
                <button onClick={() => act(() => api.reroute(task.id), '已改派（自动选人）')}>自动选人（换未试过的）</button>
                {agents.filter((a) => a.enabled && a.id !== task.agent_id).map((a) => (
                  <button key={a.id} onClick={() => act(() => api.reroute(task.id, a.id), `已改派给 ${a.name}`)}>
                    <span className={`dot ${healthDot(a).cls}`} /> {a.name}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {canCancel && (
          <button className="btn btn-ghost-danger" disabled={busy}
            onClick={() => {
              if (window.confirm(`取消任务 #${task.id}「${task.title}」？`)) void act(() => api.cancel(task.id), '任务已取消');
            }}>
            取消任务
          </button>
        )}
        <button className="btn btn-ghost-danger" disabled={busy}
          onClick={() => {
            if (window.confirm(`删除任务 #${task.id}「${task.title}」？记录一并删掉，不可恢复。`))
              void act(() => api.deleteTask(task.id), '任务已删除');
          }}>
          🗑 删除
        </button>
      </div>
    </div>
  );
}

/* ---------------- 智能体管理抽屉 ---------------- */

interface AgentManagerProps {
  agents: Agent[];
  onClose: () => void;
  onChanged: () => void;
  notify: (msg: string, isErr?: boolean) => void;
}

interface AgentForm {
  id?: number;
  name: string;
  adapter: Adapter;
  role: string;
  tags: string;
  concurrency: number;
  weight: number;
  config: string;
  baseUrl: string;
  apiKey: string;
  model: string;
  models: string[];
  hasApiKey: boolean;
  duration: number;
  size: string;
  sizes: string[];
  insecureTls: boolean;
  autoAccept: boolean;
  skillIds: number[];
  worker: string;
  scope: string;
  account: string;
  memory: string;
}

const emptyForm = (): AgentForm => ({
  name: '', adapter: 'openai_compatible', role: '', tags: '', concurrency: 1, weight: 1,
  config: CONFIG_TEMPLATE.openai_compatible, baseUrl: '', apiKey: '', model: '', models: [], hasApiKey: false, duration: 10, size: '16:9', sizes: ['16:9'], insecureTls: false, autoAccept: false, skillIds: [], worker: '', scope: 'general', account: '', memory: '',
});

export function AgentManager({ agents, skills, onClose, onChanged, notify }: AgentManagerProps & { skills: Skill[] }) {
  const [form, setForm] = useState<AgentForm | null>(null);
  const [busy, setBusy] = useState(false);
  const [tokenShown, setTokenShown] = useState<{ agent: string; token: string } | null>(null);
  const [pingResult, setPingResult] = useState<Record<number, string>>({});
  const [models, setModels] = useState<string[]>([]);
  const [modelsBusy, setModelsBusy] = useState(false);
  const [perf, setPerf] = useState<Record<number, AgentStat>>({});
  useEffect(() => {
    let alive = true;
    api.agentStats()
      .then((r) => { if (alive) setPerf(Object.fromEntries(r.agents.map((x) => [x.agent_id, x]))); })
      .catch(() => { /* 绩效加载失败不挡管理 */ });
    return () => { alive = false; };
  }, [agents]);

  function startEdit(a: Agent) {
    setForm({
      id: a.id,
      name: a.name,
      adapter: a.adapter,
      role: a.role || '',
      tags: (a.tags || []).join(', '),
      concurrency: a.concurrency ?? 1,
      weight: a.weight ?? 1,
      config: JSON.stringify(a.config_public || {}, null, 2),
      baseUrl: String(a.config_public?.base_url || a.config_public?.webhook_url || a.config_public?.relay_url || a.config_public?.bridge_url || ''),
      apiKey: '',
      model: String(a.config_public?.model || ''),
      models: (a.config_public?.models as string[]) || (a.config_public?.model ? [String(a.config_public.model)] : []),
      hasApiKey: !!a.has_api_key,
      duration: Number(a.config_public?.duration || 10),
      size: String(a.config_public?.size || '16:9'),
      sizes: (a.config_public?.sizes as string[]) || [String(a.config_public?.size || '16:9')],
      insecureTls: !!a.config_public?.insecure_tls,
      autoAccept: !!a.config_public?.auto_accept,
      skillIds: (a.config_public?.skill_ids as number[]) || [],
      worker: String(a.config_public?.worker || a.config_public?.worker_name || ''),
      scope: String(a.config_public?.scope || 'general'),
      account: String(a.config_public?.account || ''),
      memory: String(a.config_public?.memory || ''),
    });
    setModels([]);
  }

  async function save() {
    if (!form) return;
    if (!form.name.trim()) return notify('请填智能体名称', true);
    let config: Record<string, unknown>;
    if (['openai_compatible', 'openai_video', 'openai_image', 'code_render'].includes(form.adapter)) {
      if (!form.baseUrl.trim()) return notify('请填 API 地址', true);
      if (['openai_compatible', 'code_render'].includes(form.adapter) && form.models.length === 0 && !form.model.trim()) return notify('请先获取并选择模型', true);
      config = { base_url: form.baseUrl.trim().replace(/\/$/, '') };
      const ms = form.models.length ? form.models : (form.model.trim() ? [form.model.trim()] : []);
      if (ms.length) { config.models = ms; config.model = ms[0]; }
      if (form.adapter === 'code_render') { config.duration = Number(form.duration) || 15; }
      if (form.adapter === 'openai_video') { config.duration = Number(form.duration) || 10; const szs = form.sizes.length ? form.sizes : ['16:9']; config.sizes = szs; config.size = szs[0]; }
      if (form.adapter === 'openai_image') { const szs2 = form.sizes.length ? form.sizes : ['1:1']; config.sizes = szs2; config.size = szs2[0]; }
      if (form.insecureTls) config.insecure_tls = true;
      if (form.autoAccept) config.auto_accept = true;
      if (form.skillIds.length) config.skill_ids = form.skillIds;
      if (form.apiKey.trim()) config.api_key = form.apiKey.trim();
    } else if (['webhook_service', 'container_agent'].includes(form.adapter)) {
      if (!form.baseUrl.trim()) return notify('请填 Webhook 地址', true);
      config = { webhook_url: form.baseUrl.trim() };
      if (form.autoAccept) config.auto_accept = true;
      if (form.skillIds.length) config.skill_ids = form.skillIds;
      if (form.apiKey.trim()) config.api_key = form.apiKey.trim();
    } else if (form.adapter === 'muse_relay') {
      if (!form.baseUrl.trim()) return notify('请填中转站地址', true);
      if (!form.worker.trim()) return notify('请填工人名称', true);
      config = {
        relay_url: form.baseUrl.trim().replace(/\/$/, ''),
        worker: form.worker.trim(),
        scope: form.scope || 'general',
        secret_ref: 'RELAY_LEADER_TOKEN',
      };
      if (form.autoAccept) config.auto_accept = true;
      if (form.skillIds.length) config.skill_ids = form.skillIds;
    } else if (form.adapter === 'muse_network') {
      if (!form.worker.trim()) return notify('请填互联工人名称', true);
      config = { worker_name: form.worker.trim() };
      if (form.account.trim()) config.connection_id = form.account.trim();
      if (form.autoAccept) config.auto_accept = true;
      if (form.skillIds.length) config.skill_ids = form.skillIds;
    } else if (form.adapter === 'launcher_bridge') {
      if (!form.baseUrl.trim()) return notify('请填拉取桥地址', true);
      config = {
        bridge_url: form.baseUrl.trim().replace(/\/$/, ''),
        account: form.account.trim(),
        secret_ref: 'BRIDGE_TOKEN',
      };
      if (form.autoAccept) config.auto_accept = true;
      if (form.skillIds.length) config.skill_ids = form.skillIds;
    } else {
      config = {};
      if (form.autoAccept) config.auto_accept = true;
      if (form.skillIds.length) config.skill_ids = form.skillIds;
    }
    config.memory = form.memory.trim();
    const payload = {
      name: form.name.trim(),
      adapter: form.adapter,
      role: form.role,
      tags: form.tags.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean),
      concurrency: Number(form.concurrency) || 1,
      weight: Number(form.weight) || 1,
      config,
    };
    setBusy(true);
    try {
      if (form.id != null) await api.updateAgent(form.id, payload);
      else await api.createAgent(payload);
      notify(form.id != null ? '智能体已更新' : '智能体已加入军团');
      setForm(null);
      onChanged();
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存失败', true);
    } finally {
      setBusy(false);
    }
  }

  async function toggle(a: Agent) {
    try {
      await api.updateAgent(a.id, { enabled: !a.enabled });
      notify(a.enabled ? `已停用 ${a.name}` : `已启用 ${a.name}`);
      onChanged();
    } catch (e) {
      notify(e instanceof Error ? e.message : '操作失败', true);
    }
  }

  async function remove(a: Agent) {
    if (!window.confirm(`删除智能体「${a.name}」？其历史任务记录保留。`)) return;
    try {
      await api.deleteAgent(a.id);
      notify(`已删除 ${a.name}`);
      onChanged();
    } catch (e) {
      notify(e instanceof Error ? e.message : '删除失败', true);
    }
  }

  async function genToken(a: Agent) {
    if (!window.confirm(`为「${a.name}」生成新回调 token？旧 token 立即失效，新 token 只显示一次。`)) return;
    try {
      const { token } = await api.agentToken(a.id);
      setTokenShown({ agent: a.name, token });
    } catch (e) {
      notify(e instanceof Error ? e.message : '生成失败', true);
    }
  }

  async function fetchModels() {
    if (!form) return;
    if (!form.baseUrl.trim()) return notify('请先填 API 地址', true);
    setModelsBusy(true);
    try {
      const r = await api.agentModels({
        base_url: form.baseUrl.trim(), api_key: form.apiKey.trim(), agent_id: form.id,
      });
      setModels(r.models);
      if (r.models.length === 0) notify('上游没返回模型，检查地址和 key', true);
      else {
        notify(`已获取 ${r.models.length} 个模型`);
        if (form.models.length === 0 && r.models.length > 0) setForm({ ...form, model: r.models[0], models: [r.models[0]] });
      }
    } catch (e) {
      notify(e instanceof Error ? e.message : '获取模型失败', true);
    } finally {
      setModelsBusy(false);
    }
  }

  async function ping(a: Agent) {
    setPingResult((m) => ({ ...m, [a.id]: '检测中…' }));
    try {
      const r = await api.agentPing(a.id);
      setPingResult((m) => ({ ...m, [a.id]: `${r.ok ? '✓' : '✕'} ${r.detail || (r.ok ? '正常' : '异常')}` }));
      onChanged();
    } catch (e) {
      setPingResult((m) => ({ ...m, [a.id]: `✕ ${e instanceof Error ? e.message : '失败'}` }));
    }
  }

  return (
    <div className="drawer-mask" onClick={onClose}>
      <div className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-head">
          <span>🤖 智能体管理（{agents.length}）</span>
          <div>
            <button className="btn btn-primary btn-sm" onClick={() => setForm(emptyForm())}>＋ 新增</button>
            <button className="icon-btn" onClick={onClose} aria-label="关闭">✕</button>
          </div>
        </div>

        {form && (
          <div className="agent-form">
            <div className="form-title">{form.id != null ? `编辑：${form.name}` : '新增智能体'}</div>
            <label>名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如：API 网关 / worker-1 / 文案智能体号池" /></label>
            <label>接入类型
              <select
                value={form.adapter}
                onChange={(e) => {
                  const adapter = e.target.value as Adapter;
                  setForm({ ...form, adapter, config: form.id == null ? CONFIG_TEMPLATE[adapter] : form.config });
                }}
              >
                {(Object.keys(ADAPTER_LABEL) as Adapter[]).map((k) => (
                  <option key={k} value={k}>{ADAPTER_LABEL[k]}</option>
                ))}
              </select>
            </label>
            <label>角色说明<input value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} placeholder="如：视频创作与长任务，画面质量优先" /></label>
            <label>能力标签（逗号分隔）<input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} placeholder="video, 长任务, 文件" /></label>
            <label>私有记忆（只注入该成员自己的提示词，如职责、偏好、长期规矩）
              <textarea rows={3} value={form.memory} onChange={(e) => setForm({ ...form, memory: e.target.value })}
                placeholder="如：我负责文案，偏好简洁中文；交付前先自查一遍。" />
            </label>
            <label>挂载技能（该成员任务自动注入）</label>
            <SkillPicker skills={skills} value={form.skillIds} onChange={(v) => setForm({ ...form, skillIds: v })} />
            <div className="form-row">
              <label>并发上限<input type="number" min={1} value={form.concurrency} onChange={(e) => setForm({ ...form, concurrency: Number(e.target.value) })} /></label>
              <label>路由权重<input type="number" step="0.1" min={0} value={form.weight} onChange={(e) => setForm({ ...form, weight: Number(e.target.value) })} /></label>
            </div>
            {['webhook_service', 'container_agent'].includes(form.adapter) ? (
              <>
                <label>{form.adapter === 'container_agent' ? '容器智能体地址' : 'Webhook 地址'}
                  <input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} placeholder="http://<服务器地址>:8931/hook" spellCheck={false} />
                </label>
                <label>共享密钥
                  <input type="password" value={form.apiKey} onChange={(e) => setForm({ ...form, apiKey: e.target.value })} placeholder={form.hasApiKey ? '已保存，留空不修改' : '与外部服务约定的密钥'} spellCheck={false} />
                </label>
                <p className="form-hint">保存后点成员卡片「回调Token」生成令牌，填到外部服务的配置里，它才能回报结果。</p>
              </>
            ) : ['openai_compatible', 'openai_video', 'openai_image', 'code_render'].includes(form.adapter) ? (
              <>
                <label>API 地址
                  <input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} placeholder="http://服务器地址:端口/v1" spellCheck={false} />
                </label>
                <label>API Key
                  <input type="password" value={form.apiKey} onChange={(e) => setForm({ ...form, apiKey: e.target.value })}
                    placeholder={form.hasApiKey ? '已保存，留空不修改' : '粘贴上游 API Key'} autoComplete="off" spellCheck={false} />
                </label>
                {form.adapter !== 'openai_compatible' && (
                  <div className="form-row">
                    {['openai_video', 'code_render'].includes(form.adapter) && (
                      <label>时长（秒）<input type="number" min={1} max={60} value={form.duration} onChange={(e) => setForm({ ...form, duration: Number(e.target.value) })} /></label>
                    )}
                    {form.adapter !== 'code_render' && (
                    <label>比例（可多选，每个比例各生成一份）
                      <div className="size-chips">
                        {(form.adapter === 'openai_video' ? ['16:9', '9:16', '1:1', '4:3', '3:4'] : ['1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3']).map((x) => (
                          <button type="button" key={x}
                            className={`tag-toggle ${form.sizes.includes(x) ? 'tag-on' : ''}`}
                            onClick={() => setForm({ ...form, sizes: form.sizes.includes(x) ? form.sizes.filter((y) => y !== x) : [...form.sizes, x] })}>
                            {x}
                          </button>
                        ))}
                      </div>
                    </label>
                    )}
                  </div>
                )}
                {form.adapter === 'code_render' && (
                  <p className="form-hint">模型只写 HTML/Canvas 动画脚本，工作台容器内逐帧渲染成 1280×720 MP4 回任务卡。适合对话型强模型做程序动画视频。</p>
                )}
                <label className="check-label"><input type="checkbox" checked={form.insecureTls} onChange={(e) => setForm({ ...form, insecureTls: e.target.checked })} /> 忽略 HTTPS 证书校验（自签名内网服务勾选）</label>
                <label>模型（可多选，每个模型各答一份）{!['openai_compatible', 'code_render'].includes(form.adapter) ? '（可空）' : ''}
                  {form.models.length > 0 && (
                    <div className="size-chips">
                      {form.models.map((m) => (
                        <span key={m} className="attach-chip">{m}
                          <button type="button" onClick={() => setForm({ ...form, models: form.models.filter((x) => x !== m) })}>✕</button>
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="model-row">
                    {models.length > 0 ? (
                      <select value="" onChange={(e) => { const v = e.target.value; if (v && !form.models.includes(v)) setForm({ ...form, models: [...form.models, v], model: v }); }}>
                        <option value="">＋ 添加模型（可多选）</option>
                        {models.filter((m) => !form.models.includes(m)).map((m) => <option key={m} value={m}>{m}</option>)}
                      </select>
                    ) : (
                      <input value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder="点右侧自动获取，或手动填" spellCheck={false} />
                    )}
                    <button type="button" className="btn" disabled={modelsBusy} onClick={() => void fetchModels()}>
                      {modelsBusy ? '获取中…' : '自动获取模型'}
                    </button>
                  </div>
                </label>
              </>
            ) : form.adapter === 'muse_relay' ? (
              <>
                <label>中转站地址
                  <input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} placeholder="http://<服务器地址>:<端口>" spellCheck={false} />
                </label>
                <label>工人
                  <select value={form.worker || 'route'} onChange={(e) => setForm({ ...form, worker: e.target.value })}>
                    <option value="route">route（自动分配，退单自动改派）</option>
                    {['worker-2', 'worker-3', 'worker-4', 'worker-5', 'worker-7', 'worker-8'].map((w) => (
                      <option key={w} value={w}>{w}（优先，其余作后备）</option>
                    ))}
                  </select>
                </label>
                <label>任务类型（scope）
                  <select value={form.scope} onChange={(e) => setForm({ ...form, scope: e.target.value })}>
                    <option value="general">general（通用）</option>
                    <option value="media-gen">media-gen（视频/图片生成）</option>
                    <option value="research">research（调研）</option>
                    <option value="workspace-files">workspace-files（文件处理）</option>
                    <option value="run-pack">run-pack（运行任务包）</option>
                    <option value="skills-sync">skills-sync（技能同步）</option>
                  </select>
                </label>
                <p className="form-hint">签名密钥与派单令牌不填在这里：部署时放工作台容器 secrets 目录，派单自动签名、退单自动改派下一位工人。</p>
              </>
            ) : form.adapter === 'muse_network' ? (
              <>
                <label>互联工人名称
                  <input value={form.worker} onChange={(e) => setForm({ ...form, worker: e.target.value })} placeholder="如：worker-1" spellCheck={false} />
                </label>
                <label>互联连接 ID（只存工作台，不回显；编辑留空不修改）
                  <input value={form.account} onChange={(e) => setForm({ ...form, account: e.target.value })} placeholder="connection_id" spellCheck={false} />
                </label>
                <p className="form-hint">任务指派后进入「待 PMO 互联转发」，由 PMO 网关经 Muse 互联派给工人，回单用回调 Token 写回工作台。保存后点成员卡片「回调Token」生成令牌交给 PMO。</p>
              </>
            ) : form.adapter === 'launcher_bridge' ? (
              <>
                <label>拉取桥地址
                  <input value={form.baseUrl} onChange={(e) => setForm({ ...form, baseUrl: e.target.value })} placeholder="http://<服务器地址>:<端口>" spellCheck={false} />
                </label>
                <label>账号名称（留空=按额度规则自动分配）
                  <input value={form.account} onChange={(e) => setForm({ ...form, account: e.target.value })} placeholder="如：account-1" spellCheck={false} />
                </label>
                <p className="form-hint">桥令牌不填在这里：部署时把 BRIDGE_TOKEN 配进工作台容器环境变量，工作台自动带上。</p>
              </>
            ) : (
              <p className="form-hint">示例智能体无需配置，保存后启用即可联调群聊与认领流程。</p>
            )}
            <label className="check-label"><input type="checkbox" checked={form.autoAccept} onChange={(e) => setForm({ ...form, autoAccept: e.target.checked })} /> 免验收（该成员任务完成直接算完成，不用点验收通过）</label>
            <div className="form-actions">
              <button className="btn" onClick={() => setForm(null)}>取消</button>
              <button className="btn btn-primary" disabled={busy} onClick={save}>{busy ? '保存中…' : '保存'}</button>
            </div>
          </div>
        )}

        <div className="agent-admin-list">
          {agents.map((a) => {
            const dot = healthDot(a);
            const pf = perf[a.id];
            return (
              <div key={a.id} className={`agent-admin ${a.enabled ? '' : 'agent-disabled'}`}>
                <div className="agent-admin-main">
                  <Avatar name={a.name} />
                  <div className="agent-admin-info">
                    <div className="agent-admin-name">
                      <span className={`dot ${dot.cls}`} title={dot.label} /> {a.name}
                      <span className="adapter-chip">{ADAPTER_LABEL[a.adapter] || a.adapter}</span>
                    </div>
                    <div className="agent-admin-sub">
                      {a.role || '未填角色'} · 运行中 {a.running ?? 0}/{a.concurrency ?? 1}
                      {a.last_heartbeat ? ` · 心跳 ${fmtTime(a.last_heartbeat)}` : ''}
                    </div>
                    {pf && (
                      <div className="agent-perf">
                        📊 今日完成 {pf.today_done} · 本周 {pf.week_done} · 成功率 {pf.success_rate == null ? '—' : `${Math.round(pf.success_rate * 100)}%`} · 在手 {pf.in_hand}
                        {pf.quota != null ? ` · 额度 ${quotaText(pf.quota)}` : ''}
                      </div>
                    )}
                    <div className="tag-row">{(a.tags || []).map((t) => <span key={t} className="tag-chip">{t}</span>)}</div>
                    {pingResult[a.id] && <div className="ping-result">{pingResult[a.id]}</div>}
                  </div>
                </div>
                <div className="channel-card-actions">
                  <button className="btn btn-sm" onClick={() => ping(a)}>Ping</button>
                  {['muse_relay', 'launcher_bridge', 'webhook_service', 'container_agent', 'muse_network'].includes(a.adapter) && (
                    <button className="btn btn-sm" title="给外部执行端回调工作台用的身份令牌" onClick={() => genToken(a)}>回调Token</button>
                  )}
                  <button className="btn btn-sm" onClick={() => startEdit(a)}>编辑</button>
                  <button className="btn btn-sm" onClick={() => toggle(a)}>{a.enabled ? '停用' : '启用'}</button>
                  <button className="btn btn-sm btn-ghost-danger" onClick={() => remove(a)}>删除</button>
                </div>
              </div>
            );
          })}
          {agents.length === 0 && <div className="empty-hint">还没有智能体，点「＋ 新增」把 API网关、中转站工人、文案智能体 等接进来。</div>}
        </div>
      </div>

      {tokenShown && (
        <Modal title={`回调 Token — ${tokenShown.agent}`} onClose={() => setTokenShown(null)}>
          <p className="modal-note">只显示这一次，后端只存哈希。智能体回调时放请求头 <code>X-Agent-Token</code>。</p>
          <div className="token-box">{tokenShown.token}</div>
          <div className="form-actions">
            <button className="btn btn-primary" onClick={() => {
              void navigator.clipboard?.writeText(tokenShown.token);
              notify('Token 已复制');
            }}>复制</button>
            <button className="btn" onClick={() => setTokenShown(null)}>我已保存</button>
          </div>
        </Modal>
      )}
    </div>
  );
}


/* ---------------- 频道管理 ---------------- */

interface ChannelManagerProps {
  channels: Channel[];
  onClose: () => void;
  onChanged: () => void;
  notify: (msg: string, isErr?: boolean) => void;
}

export function ChannelManager({ channels, skills, agents, onClose, onChanged, notify }: ChannelManagerProps & { skills: Skill[]; agents: Agent[] }) {
  const [form, setForm] = useState<{ id?: number; name: string; icon: string; tags: string; skillIds: number[]; defaultAgentId: number } | null>(null);
  const [busy, setBusy] = useState(false);

  async function save() {
    if (!form) return;
    if (!form.name.trim()) return notify('请填频道名称', true);
    const payload = {
      name: form.name.trim(),
      icon: form.icon.trim() || '💬',
      default_tags: form.tags.split(/[,，\s]+/).map((x) => x.trim()).filter(Boolean),
      skill_ids: form.skillIds,
      default_agent_id: form.defaultAgentId,
    };
    setBusy(true);
    try {
      if (form.id != null) await api.updateChannel(form.id, payload);
      else await api.createChannel(payload);
      notify(form.id != null ? '频道已更新' : '频道已创建');
      setForm(null);
      onChanged();
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存失败', true);
    } finally {
      setBusy(false);
    }
  }

  async function remove(c: Channel) {
    if (!window.confirm(`删除频道「${c.name}」？频道内消息一并删除，未结束任务的频道删不掉。`)) return;
    try {
      await api.deleteChannel(c.id);
      notify(`已删除频道 ${c.name}`);
      onChanged();
    } catch (e) {
      notify(e instanceof Error ? e.message : '删除失败', true);
    }
  }

  return (
    <Modal title="频道管理" onClose={onClose} wide>
      <p className="modal-note">频道完全自定义：名称、图标、默认能力标签都由你定。频道默认标签会在该频道发任务时自动带上，帮智能体按能力认领。</p>
      <div className="channel-grid">
        {channels.map((c) => (
          <div key={c.id} className="channel-card">
            <div className="channel-card-main">
              <span className="channel-card-icon">{c.icon || '💬'}</span>
              <div>
                <div className="member-name">{c.name}</div>
                <div className="tag-row">
                  {(c.default_tags || []).map((t) => <span key={t} className="tag-chip">{t}</span>)}
                  {(c.default_tags || []).length === 0 && <span className="member-role">无默认标签</span>}
                  {c.default_agent_id ? <span className="tag-chip">默认：{agents.find((a) => a.id === c.default_agent_id)?.name || c.default_agent_id}</span> : null}
                </div>
              </div>
            </div>
            <div className="channel-card-actions">
              <button className="btn btn-sm" onClick={() => setForm({ id: c.id, name: c.name, icon: c.icon || '', tags: (c.default_tags || []).join(', '), skillIds: c.skill_ids || [], defaultAgentId: c.default_agent_id || 0 })}>编辑</button>
              <button className="btn btn-sm btn-ghost-danger" onClick={() => void remove(c)}>删除</button>
            </div>
          </div>
        ))}
      </div>
      {form ? (
        <div className="agent-form">
          <div className="form-row">
            <label>图标<input value={form.icon} onChange={(e) => setForm({ ...form, icon: e.target.value })} placeholder="🎬" maxLength={4} /></label>
            <label>频道名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="比如：视频创作" /></label>
          </div>
          <label>默认能力标签（逗号分隔，可空）<input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} placeholder="video, writing" /></label>
          <label>默认成员（本频道任务自动派给它，@指定优先）
            <select value={form.defaultAgentId} onChange={(e) => setForm({ ...form, defaultAgentId: Number(e.target.value) })}>
              <option value={0}>无（自动认领）</option>
              {agents.filter((a) => a.enabled).map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </select>
          </label>
          <label>频道挂载技能（本频道任务自动注入）</label>
          <SkillPicker skills={skills} value={form.skillIds} onChange={(v) => setForm({ ...form, skillIds: v })} />
          <div className="form-actions">
            <button className="btn btn-primary" disabled={busy} onClick={() => void save()}>{form.id != null ? '保存修改' : '创建频道'}</button>
            <button className="btn" onClick={() => setForm(null)}>取消</button>
          </div>
        </div>
      ) : (
        <button className="btn btn-primary" onClick={() => setForm({ name: '', icon: '💬', tags: '', skillIds: [], defaultAgentId: 0 })}>＋ 新建频道</button>
      )}
    </Modal>
  );
}

export function AttachmentList({ items }: { items?: Attachment[] }) {
  if (!items || items.length === 0) return null;
  return (
    <div className="task-artifacts">
      {items.map((a, i) => {
        const url = fileUrl(a.url);
        if (/\.(png|jpe?g|webp|gif)(\?|$)/i.test(a.url) || (a.mime || '').startsWith('image/'))
          return <a key={i} href={url} target="_blank" rel="noreferrer"><img className="task-media attach-img" src={url} alt={a.name} /></a>;
        if (/\.mp4(\?|$)/i.test(a.url) || (a.mime || '').startsWith('video/'))
          return <video key={i} className="task-media" src={url} controls preload="metadata" />;
        return <a key={i} href={url} target="_blank" rel="noreferrer">📎 {a.name}</a>;
      })}
    </div>
  );
}

/* ---------- 技能库 ---------- */
export function SkillPicker({ skills, value, onChange }: {
  skills: Skill[]; value: number[]; onChange: (v: number[]) => void;
}) {
  if (skills.length === 0) return <div className="empty-hint">技能库为空，先在左侧栏「技能库」添加</div>;
  return (
    <div className="size-chips">
      {skills.map((sk) => (
        <button key={sk.id} type="button" title={sk.description || ''}
          className={`size-chip ${value.includes(sk.id) ? 'size-chip-on' : ''}`}
          onClick={() => onChange(value.includes(sk.id) ? value.filter((i) => i !== sk.id) : [...value, sk.id])}>
          🧩 {sk.name}
        </button>
      ))}
    </div>
  );
}

export function SkillManager({ skills, onClose, onChanged, notify }: {
  skills: Skill[]; onClose: () => void; onChanged: () => void;
  notify: (m: string, e?: boolean) => void;
}) {
  const [editing, setEditing] = useState<Skill | null>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [content, setContent] = useState('');
  const [busy, setBusy] = useState(false);
  function start(sk?: Skill) {
    setEditing(sk || { id: 0, name: '' });
    setName(sk?.name || ''); setDescription(sk?.description || ''); setContent(sk?.content || '');
  }
  async function save() {
    if (!name.trim()) return notify('技能名不能为空', true);
    setBusy(true);
    try {
      if (editing && editing.id) await api.updateSkill(editing.id, { name, description, content });
      else await api.createSkill({ name, description, content });
      notify('技能已保存'); setEditing(null); onChanged();
    } catch (e) { notify(e instanceof Error ? e.message : '保存失败', true); }
    finally { setBusy(false); }
  }
  return (
    <Modal title="🧩 技能库" onClose={onClose} wide>
      <p className="modal-hint">技能 = 一段指令正文。挂到成员或频道后，发任务时自动拼进模型提示词；也可从 SKILL.md 文件导入。</p>
      {!editing && (
        <>
          <div className="channel-grid">
            {skills.map((sk) => (
              <div key={sk.id} className="channel-card">
                <div className="member-name">🧩 {sk.name}</div>
                <div className="member-role">{sk.description || `${(sk.content || '').length} 字`}</div>
                <div className="channel-card-actions">
                  <button className="btn btn-sm" onClick={() => start(sk)}>编辑</button>
                  <button className="btn btn-sm btn-danger" onClick={async () => {
                    if (!window.confirm(`删除技能「${sk.name}」？`)) return;
                    await api.deleteSkill(sk.id); onChanged();
                  }}>删除</button>
                </div>
              </div>
            ))}
            {skills.length === 0 && <div className="empty-hint">暂无技能</div>}
          </div>
          <div className="form-actions">
            <label className="btn btn-ghost btn-sm">
              📁 导入 SKILL.md
              <input type="file" accept=".md,.txt" hidden onChange={async (e) => {
                const f = e.target.files?.[0]; if (!f) return;
                const text = await f.text();
                const m = text.match(/^#\s+(.+)$/m);
                setEditing({ id: 0, name: '' });
                setName(m ? m[1].trim().slice(0, 40) : f.name.replace(/\.(md|txt)$/i, ''));
                setContent(text);
              }} />
            </label>
            <button className="btn btn-primary" onClick={() => start()}>＋ 新技能</button>
          </div>
        </>
      )}
      {editing && (
        <>
          <label>技能名<input value={name} onChange={(e) => setName(e.target.value)} placeholder="如：代码规范 / 大场面提示词SOP" /></label>
          <label>一句话说明<input value={description} onChange={(e) => setDescription(e.target.value)} /></label>
          <label>技能正文（发任务时注入模型）
            <textarea rows={12} value={content} onChange={(e) => setContent(e.target.value)} />
          </label>
          <div className="form-actions">
            <button className="btn" onClick={() => setEditing(null)}>取消</button>
            <button className="btn btn-primary" disabled={busy} onClick={() => void save()}>{busy ? '保存中…' : '保存'}</button>
          </div>
        </>
      )}
    </Modal>
  );
}
