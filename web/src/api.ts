// API 客户端：严格按 docs/api-contract.md。
// 后端地址：localStorage.server_url（PC/安卓壳首次填写）；为空时同源 /api（容器直出 Web）。
// 登录 token：localStorage.mlw_token。

export type Adapter =
  | 'openai_compatible'
  | 'openai_video'
  | 'openai_image'
  | 'code_render'
  | 'muse_relay'
  | 'launcher_bridge'
  | 'webhook_service'
  | 'container_agent'
  | 'muse_network'
  | 'mock';

export interface Channel {
  id: number;
  name: string;
  icon?: string;
  default_tags?: string[];
  sort?: number;
  skill_ids?: number[];
  default_agent_id?: number | null;
}

export interface Agent {
  id: number;
  name: string;
  adapter: Adapter;
  role?: string;
  tags?: string[];
  enabled: boolean;
  health?: string; // 原始 health（仅参考）
  presence?: string; // online | network_standby | stale | unknown | offline | disabled
  presence_label?: string;
  heartbeat_age_seconds?: number | null;
  awaiting?: number;
  concurrency?: number;
  running?: number;
  weight?: number;
  last_heartbeat?: string | null;
  config_public?: Record<string, unknown>;
  has_api_key?: boolean;
}

export type TaskStatus =
  | 'pending_approval'
  | 'queued'
  | 'claimed'
  | 'awaiting_pmo'
  | 'running'
  | 'review'
  | 'done'
  | 'blocked'
  | 'failed'
  | 'cancelled';

export interface TaskEvent {
  id?: number;
  kind?: string;
  stage?: string;
  log?: string;
  detail?: string;
  created_at?: string;
}

export interface Artifact {
  id?: number;
  kind?: string;
  name?: string;
  url?: string;
  path?: string;
}

export interface Skill {
  id: number; name: string; description?: string; content?: string;
}

export interface MemoryItem {
  id: number; title: string; content?: string;
  source_task_id?: number | null; channel_id?: number | null; created_at?: string;
}

export interface PlanItem {
  title: string; body?: string; assignee_hint?: string; acceptance?: string;
  agent_id?: number | null;
}

export interface ChecklistItem {
  id: number; title: string; note?: string; status: 'todo' | 'doing' | 'done';
  source?: string; channel_id?: number | null; created_at?: string;
  last_task_id?: number | null; last_task_status?: string | null; last_task_title?: string | null;
}

export interface Attachment { name: string; url: string; size?: number; mime?: string }

export interface Task {
  id: number;
  channel_id: number;
  title: string;
  body?: string;
  tags?: string[];
  priority?: string | number;
  assign_mode?: 'auto' | 'mention' | 'broadcast';
  status: TaskStatus;
  agent_id?: number | null;
  agent_name?: string | null;
  result?: string | null;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
  claimed_at?: string | null;
  finished_at?: string | null;
  attempts?: number;
  waiting_seconds?: number | null;
  waiting_overdue?: boolean;
  needs_approval?: boolean;
  checklist_id?: number | null;
  events?: TaskEvent[];
  attachments?: Attachment[];
  artifacts?: Artifact[];
}

export interface Message {
  id: number;
  channel_id: number;
  author_type: 'leader' | 'agent' | 'system';
  author_id?: number | null;
  author_name?: string;
  body: string;
  attachments?: Attachment[];
  created_at?: string;
}

export type FeedItem =
  | ({ kind: 'message' } & Message)
  | ({ kind: 'task' } & Task);

export interface Stats {
  today_done: number;
  running: number;
  awaiting_pmo?: number;
  queued: number;
  pending_approval: number;
  agents?: Agent[];
}

export interface AgentStat {
  agent_id: number; id: number; name: string; adapter?: string; enabled?: boolean;
  today_done: number; week_done: number; done: number; failed: number; blocked: number;
  success_rate: number | null; in_hand: number; running: number;
  quota?: Record<string, unknown> | number | string | null; quota_key?: string | null;
}

export interface AgentStatsResp {
  date: string; week_start: string; agents: AgentStat[];
  quota_raw?: { workers?: Record<string, unknown>; updated_at?: unknown; load?: unknown } | null;
}

export interface Schedule {
  id: number; title: string; body?: string;
  channel_id: number; channel_name?: string | null;
  agent_id?: number | null; agent_name?: string | null;
  cron_kind: 'once' | 'daily' | 'weekly';
  run_at?: string | null; time_of_day?: string | null; weekday?: number | null;
  enabled: boolean; last_run_at?: string | null; next_run_at?: string | null;
  created_at?: string; updated_at?: string;
}

export interface ReportTask {
  id: number; title: string; status?: string; agent_name?: string | null;
  error?: string | null; finished_at?: string | null;
}

export interface DailyReport {
  date: string;
  yesterday: { date: string; count: number; tasks: ReportTask[] };
  blocked: ReportTask[];
  today_todo: {
    checklist: { id: number; title: string; channel_id?: number | null }[];
    queued: ReportTask[]; count: number;
  };
  pending_approval: ReportTask[];
  text: string;
}

export interface LedgerEntry {
  id: number; channel_id?: number | null; channel_name?: string | null;
  kind: 'income' | 'cost'; amount: number; note?: string;
  entry_date: string; created_at?: string;
}

export interface BusinessChannel {
  channel_id: number; name: string; icon?: string;
  income: number; cost: number; net: number;
  tasks: { todo: number; doing: number; done: number; blocked: number };
}

export interface BusinessSummary {
  month: string; income: number; cost: number; net: number;
  channels: BusinessChannel[];
  unassigned: { income: number; cost: number; net: number };
}

export interface VideoQuotaAccount {
  id?: number | string | null; label: string; health?: string | null;
  cooling: boolean; cooldown_until?: string | null; cooldown_left_s?: number | null;
  cooldown_reason?: string | null; video_24h_count?: number | null;
  video_next_slot_at?: string | null; weekly_pct?: number | null;
  weekly_reset?: string | null; extra_quota?: number | string | null;
  video_7d_count?: number; video_7d_oldest?: string | null; video_est_recovery?: string | null;
}
export interface VideoQuota {
  configured: boolean; source: string; has_admin_key: boolean;
  accounts: VideoQuotaAccount[]; available: number; total: number;
  quota_exhausted: { task_id: number; title: string; at?: string | null; text: string } | null;
  note: string; fetched_at: string; error: string | null;
}

export type NotifyFormat = 'feishu' | 'wecom' | 'generic';
// 例外收件箱（durable 任务抛出的待拍板项；created_at/expires_at 为 epoch 秒）
export type DurableExceptionKind = 'redline' | 'blocked' | 'quota' | 'verify_failed';
export interface DurableException {
  id: number;
  task_id: number;
  task_title?: string | null;
  task_state?: string | null;
  kind: DurableExceptionKind | string;
  summary?: string;
  options?: string | string[]; // 后端存 JSON 字符串，界面侧解析
  state: 'pending' | 'approved' | 'rejected' | 'expired' | string;
  prev_state?: string;
  created_at?: number | null;
  expires_at?: number | null;
  decided_at?: number | null;
  decided_by?: string;
}

export interface NotifySettings {
  configured: boolean; webhook_url_masked: string;
  format: NotifyFormat;
  events: { done: boolean; blocked: boolean; pending_approval: boolean };
}

const TOKEN_KEY = 'mlw_token';
const SERVER_KEY = 'server_url';

export function getServerUrl(): string {
  return localStorage.getItem(SERVER_KEY) || '';
}

export function setServerUrl(url: string) {
  let v = url.trim().replace(/\/+$/, '');
  if (v && !/^https?:\/\//i.test(v)) v = `http://${v}`;
  if (v) localStorage.setItem(SERVER_KEY, v);
  else localStorage.removeItem(SERVER_KEY);
}

/** API base：server_url 已含 /api 结尾则直接用，否则拼 /api；未设置走同源 /api。 */
export function apiBase(): string {
  const s = getServerUrl();
  if (!s) return '/api';
  return s.endsWith('/api') ? s : `${s}/api`;
}

export function getToken(): string {
  return localStorage.getItem(TOKEN_KEY) || '';
}

export function setToken(t: string) {
  if (t) localStorage.setItem(TOKEN_KEY, t);
  else { localStorage.removeItem(TOKEN_KEY); localStorage.removeItem('mlw_role'); }
}

export function setRole(r: string) { localStorage.setItem('mlw_role', r); }
export function getRole(): string { return localStorage.getItem('mlw_role') || 'leader'; }

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit & { timeoutMs?: number }): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(init?.headers as Record<string, string> | undefined),
  };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let resp: Response;
  try {
    const { timeoutMs, ...rest } = init || {};
    resp = await fetch(`${apiBase()}${path}`, { ...rest, headers, signal: AbortSignal.timeout(timeoutMs ?? 10000) });
  } catch {
    throw new ApiError(0, '连不上后端，请检查后端地址与网络');
  }
  if (!resp.ok) {
    let detail = `请求失败（${resp.status}）`;
    try {
      const data = (await resp.json()) as { detail?: unknown; message?: string };
      if (typeof data.detail === 'string') detail = data.detail;
      else if (data.message) detail = data.message;
    } catch {
      /* 非 JSON 错误体，保留默认文案 */
    }
    throw new ApiError(resp.status, detail);
  }
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });
const put = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'PUT', body: JSON.stringify(body) });
const patch = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'PATCH', body: JSON.stringify(body) });
const del = <T>(path: string) => request<T>(path, { method: 'DELETE' });

export const api = {
  authStatus: () => request<{ setup_done: boolean }>('/auth/status'),
  setup: (password: string) => post<{ token?: string }>('/auth/setup', { password }),
  login: (password: string) => post<{ token: string; role?: string; expires_at?: string }>('/auth/login', { password }),
  health: () =>
    request<{ ok: boolean; version?: string; agents_online?: number; tasks_running?: number }>('/health'),
  stats: () => request<Stats>('/stats'),

  channels: () => request<Channel[]>('/channels'),
  createChannel: (body: { name: string; icon?: string; default_tags?: string[]; skill_ids?: number[]; default_agent_id?: number }) =>
    post<Channel>('/channels', body),
  updateChannel: (id: number, body: Partial<Channel>) => patch<Channel>(`/channels/${id}`, body),
  deleteChannel: (id: number) => del<void>(`/channels/${id}`),

  agents: () => request<Agent[]>('/agents'),
  createAgent: (body: Record<string, unknown>) => post<Agent>('/agents', body),
  updateAgent: (id: number, body: Record<string, unknown>) => patch<Agent>(`/agents/${id}`, body),
  deleteAgent: (id: number) => del<void>(`/agents/${id}`),
  agentToken: (id: number) => post<{ token: string }>(`/agents/${id}/token`),
  agentPing: (id: number) => post<{ ok: boolean; detail?: string }>(`/agents/${id}/ping`),
  agentModels: (body: { base_url: string; api_key?: string; agent_id?: number }) =>
    post<{ models: string[] }>('/agents/models', body),

  feed: (channelId: number, limit = 100) =>
    request<FeedItem[]>(`/channels/${channelId}/feed?limit=${limit}`),
  skills: () => request<Skill[]>('/skills'),
  createSkill: (body: Partial<Skill>) => post<Skill>('/skills', body),
  updateSkill: (id: number, body: Partial<Skill>) =>
    request<Skill>(`/skills/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteSkill: (id: number) => request(`/skills/${id}`, { method: 'DELETE' }),
  checklist: () => request<ChecklistItem[]>('/checklist'),
  addChecklist: (title: string, channelId?: number | null) => post<ChecklistItem>('/checklist', { title, channel_id: channelId ?? null }),
  updateChecklist: (id: number, body: Partial<ChecklistItem>) =>
    request<ChecklistItem>(`/checklist/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteChecklist: (id: number) => request(`/checklist/${id}`, { method: 'DELETE' }),
  clearChecklist: () => request('/checklist', { method: 'DELETE' }),
  importItems: (body: { text: string; target: string; channel_id?: number; source?: string }) =>
    post<{ ok: boolean; created: number }>('/import', body),
  clearFeed: (channelId: number) =>
    request<{ ok: boolean; kept_running: number }>(`/channels/${channelId}/feed`, { method: 'DELETE' }),
  sendMessage: (channelId: number, body: string, attachments: Attachment[] = []) =>
    post<Message>(`/channels/${channelId}/messages`, { body, attachments }),
  upload: async (file: File): Promise<Attachment> => {
    const fd = new FormData();
    fd.append('file', file);
    const token = localStorage.getItem('mlw_token') || '';
    const resp = await fetch(`${getServerUrl()}/api/upload`, {
      method: 'POST', body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) throw new Error(`上传失败 (${resp.status})`);
    return resp.json();
  },

  tasks: (params?: { status?: string; channel_id?: number }) => {
    const q = new URLSearchParams();
    if (params?.status) q.set('status', params.status);
    if (params?.channel_id != null) q.set('channel_id', String(params.channel_id));
    const s = q.toString();
    return request<Task[]>(`/tasks${s ? `?${s}` : ''}`);
  },
  createTask: (body: {
    channel_id: number;
    title: string;
    body: string;
    tags?: string[];
    priority?: string;
    assign_mode: 'auto' | 'mention' | 'broadcast';
    attachments?: Attachment[];
    auto_accept?: boolean;
    agent_id?: number;
    needs_approval?: boolean;
    use_channel_default?: boolean;
    checklist_id?: number;
  }) => post<Task>('/tasks', body),
  approve: (id: number, opinion?: string) => post<Task>(`/tasks/${id}/approve`, { opinion }),
  reject: (id: number, opinion: string) => post<Task>(`/tasks/${id}/reject`, { opinion }),
  reroute: (id: number, agentId?: number) =>
    post<Task>(`/tasks/${id}/reroute`, agentId != null ? { agent_id: agentId } : {}),
  cancel: (id: number) => post<Task>(`/tasks/${id}/cancel`),
  deleteTask: (id: number) => del<void>(`/tasks/${id}`),
  review: (id: number, action: 'accept' | 'return', opinion?: string) =>
    post<Task>(`/tasks/${id}/review`, { action, opinion }),

  // 幕僚长：给目标拆解（模型调用慢，长超时）+ 确认批量派发
  plan: (body: { goal: string; channel_id?: number; agent_id?: number }) =>
    request<{ goal: string; channel_id?: number; planner: { id: number; name: string }; items: PlanItem[] }>(
      '/plan', { method: 'POST', body: JSON.stringify(body), timeoutMs: 200000 }),
  planConfirm: (body: { channel_id: number; goal?: string; items: PlanItem[] }) =>
    post<{ created: number; tasks: Task[] }>('/plan/confirm', body),

  // 公司记忆
  memories: (params?: { channel_id?: number; q?: string }) => {
    const qs = new URLSearchParams();
    if (params?.channel_id != null) qs.set('channel_id', String(params.channel_id));
    if (params?.q) qs.set('q', params.q);
    const s = qs.toString();
    return request<MemoryItem[]>(`/memories${s ? `?${s}` : ''}`);
  },
  createMemory: (body: { title: string; content?: string; channel_id?: number | null }) =>
    post<MemoryItem>('/memories', body),
  deleteMemory: (id: number) => del<{ ok: boolean }>(`/memories/${id}`),

  // 绩效/额度
  agentStats: () => request<AgentStatsResp>('/agents/stats'),
  videoQuota: () => request<VideoQuota>('/video-quota'),
  saveVideoQuota: (body: { quota_url?: string; admin_key?: string }) =>
    put<{ configured: boolean; quota_url: string; has_admin_key: boolean }>('/settings/video-quota', body),

  // 定时/周期任务
  schedules: () => request<Schedule[]>('/schedules'),
  createSchedule: (body: {
    title: string; body?: string; channel_id: number; agent_id?: number | null;
    cron_kind: 'once' | 'daily' | 'weekly'; run_at?: string | null;
    time_of_day?: string | null; weekday?: number | null; enabled?: boolean;
  }) => post<Schedule>('/schedules', body),
  updateSchedule: (id: number, body: Partial<Schedule>) =>
    patch<Schedule>(`/schedules/${id}`, body),
  deleteSchedule: (id: number) => del<{ ok: boolean }>(`/schedules/${id}`),


  // 经营看板（账本）
  ledger: (month?: string) =>
    request<LedgerEntry[]>(`/ledger${month ? `?month=${encodeURIComponent(month)}` : ''}`),
  createLedger: (body: { channel_id?: number | null; kind: 'income' | 'cost';
    amount: number; note?: string; entry_date?: string }) =>
    post<LedgerEntry>('/ledger', body),
  deleteLedger: (id: number) => del<{ ok: boolean }>(`/ledger/${id}`),
  businessSummary: (month?: string) =>
    request<BusinessSummary>(`/business/summary${month ? `?month=${encodeURIComponent(month)}` : ''}`),

  // 对外通知设置（webhook 地址只回脱敏版）
  notifySettings: () => request<NotifySettings>('/settings/notify'),
  saveNotifySettings: (body: { webhook_url?: string; format?: NotifyFormat;
    events?: NotifySettings['events'] }) => put<NotifySettings>('/settings/notify', body),
  testNotify: () => post<{ ok: boolean; status: number; format: NotifyFormat }>('/settings/notify/test'),

  // 例外收件箱：待拍板列表 + 批准/拒绝（批准后任务原地续跑，拒绝进 blocked）
  durableExceptions: (state = 'pending') =>
    request<DurableException[]>(`/durable/exceptions?state=${encodeURIComponent(state)}`),
  decideException: (id: number, decision: 'approved' | 'rejected') =>
    post<{ exception: DurableException }>(`/durable/exceptions/${id}/decide`, { decision }),

  // 每日战报
  dailyReport: (date?: string) =>
    request<DailyReport>(`/report/daily${date ? `?date=${encodeURIComponent(date)}` : ''}`),
};

export interface SseHandlers {
  onEvent: (type: string, data: unknown) => void;
  onState: (connected: boolean) => void;
}

/**
 * SSE 实时事件。用 fetch 流式读取以便带 Authorization 头（EventSource 带不了）。
 * 断线指数退避重连；返回停止函数。
 */
export function subscribeEvents(handlers: SseHandlers): () => void {
  let stopped = false;
  let controller: AbortController | null = null;
  let retryMs = 1000;

  async function loop() {
    while (!stopped) {
      try {
        controller = new AbortController();
        const token = getToken();
        const resp = await fetch(`${apiBase()}/events`, {
          headers: {
            Accept: 'text/event-stream',
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
          },
          signal: controller.signal,
        });
        if (!resp.ok || !resp.body) throw new Error(`SSE ${resp.status}`);
        handlers.onState(true);
        retryMs = 1000;
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          let idx: number;
          while ((idx = buf.indexOf('\n\n')) >= 0) {
            const raw = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            let type = 'message';
            const dataLines: string[] = [];
            for (const line of raw.split('\n')) {
              if (line.startsWith('event:')) type = line.slice(6).trim();
              else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
            }
            if (dataLines.length) {
              try {
                handlers.onEvent(type, JSON.parse(dataLines.join('\n')));
              } catch {
                handlers.onEvent(type, dataLines.join('\n'));
              }
            }
          }
        }
        throw new Error('SSE closed');
      } catch {
        if (stopped) return;
        handlers.onState(false);
        await new Promise((r) => setTimeout(r, retryMs));
        retryMs = Math.min(retryMs * 2, 30000);
      }
    }
  }

  void loop();
  return () => {
    stopped = true;
    controller?.abort();
  };
}

export function fileUrl(url: string): string {
  return url.startsWith('http') ? url : `${getServerUrl()}${url}`;
}
