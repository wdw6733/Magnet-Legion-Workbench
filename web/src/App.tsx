import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api, fileUrl, getServerUrl, getToken, setServerUrl, setToken, subscribeEvents,
  ApiError, type Agent, type Attachment, type ChecklistItem, type Skill, type Channel, type FeedItem, type Stats, type Task,
} from './api';
import { AgentManager, Avatar, ChannelManager, Modal, SkillManager, TaskCard, fmtTime, healthDot } from './components';

type AuthState = 'checking' | 'setup' | 'login' | 'ready' | 'unreachable';

const ACTIVE_STATUSES = ['pending_approval', 'queued', 'claimed', 'running', 'review', 'blocked'];

export default function App() {
  const [auth, setAuth] = useState<AuthState>('checking');
  const [boardW, setBoardW] = useState(() => Number(localStorage.getItem('legion-board-w')) || 560);
  const dragBoard = (e: React.PointerEvent) => {
    e.preventDefault();
    const startX = e.clientX; const startW = boardW;
    const move = (ev: PointerEvent) => {
      const w = Math.min(Math.max(startW + (startX - ev.clientX), 300), window.innerWidth - 420);
      setBoardW(w); localStorage.setItem('legion-board-w', String(w));
    };
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  };
  const [channels, setChannels] = useState<Channel[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>('');
  const [allTasks, setAllTasks] = useState<Task[]>([]);
  const [checklist, setChecklist] = useState<ChecklistItem[]>([]);
  const [selectedCheckId, setSelectedCheckId] = useState<number | null>(null);
  const [dispatchTo, setDispatchTo] = useState(-1);
  const autoSelChannelRef = useRef<number | null>(null);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [skillMgrOpen, setSkillMgrOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [fold, setFold] = useState<Record<string, boolean>>(() => {
    try { return JSON.parse(localStorage.getItem('legion-fold') || '{}'); } catch { return {}; }
  });
  const toggleFold = (k: string) => setFold((f) => {
    const n = { ...f, [k]: !f[k] };
    localStorage.setItem('legion-fold', JSON.stringify(n));
    return n;
  });
  const [stats, setStats] = useState<Stats | null>(null);
  const [channelId, setChannelId] = useState<number | null>(null);
  const [sseOn, setSseOn] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [agentMgrOpen, setAgentMgrOpen] = useState(false);
  const [channelMgrOpen, setChannelMgrOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toast, setToast] = useState<{ msg: string; err?: boolean } | null>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  const channelIdRef = useRef<number | null>(null);
  channelIdRef.current = channelId;

  const notify = useCallback((msg: string, err?: boolean) => {
    setToast({ msg, err });
    window.setTimeout(() => setToast(null), 3600);
  }, []);

  /* ---------- 数据加载 ---------- */
  const loadFeed = useCallback(async (cid: number) => {
    try {
      setFeed(await api.feed(cid));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setAuth('login');
    }
  }, []);

  const loadAll = useCallback(async () => {
    const [chs, ags, st, tasks, cl, sk] = await Promise.all([
      api.channels(), api.agents(), api.stats().catch(() => null), api.tasks().catch(() => [] as Task[]),
      api.checklist().catch(() => [] as ChecklistItem[]),
      api.skills().catch(() => [] as Skill[]),
    ]);
    chs.sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0) || a.id - b.id);
    setChannels(chs);
    setAgents(ags);
    if (st) setStats(st);
    setAllTasks(tasks);
    setChecklist(cl);
    setSkills(sk);
    const cur = channelIdRef.current;
    const next = cur != null && chs.some((c) => c.id === cur) ? cur : chs[0]?.id ?? null;
    setChannelId(next);
    if (next != null) await loadFeed(next);
  }, [loadFeed]);

  /* ---------- 鉴权启动 ---------- */
  useEffect(() => {
    (async () => {
      try {
        const { setup_done } = await api.authStatus();
        if (!setup_done) return setAuth('setup');
        if (!getToken()) return setAuth('login');
        await loadAll();
        setAuth('ready');
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) setAuth('login');
        else setAuth('unreachable');
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* ---------- SSE 实时 + 轮询兜底 ---------- */
  useEffect(() => {
    if (auth !== 'ready') return;
    const refresh = () => { void loadAll(); };
    const stop = subscribeEvents({
      onState: setSseOn,
      onEvent: () => refresh(),
    });
    // SSE 断开时轮询兜底；连通时低频校准一次，防漏事件。
    const timer = window.setInterval(() => {
      refresh();
    }, 15000);
    const fastPoll = window.setInterval(() => {
      if (!sseOnRef.current) refresh();
    }, 6000);
    return () => {
      stop();
      window.clearInterval(timer);
      window.clearInterval(fastPoll);
    };
  }, [auth, loadAll]);

  const sseOnRef = useRef(false);
  sseOnRef.current = sseOn;

  /* ---------- 切频道 ---------- */
  useEffect(() => {
    if (auth === 'ready' && channelId != null) void loadFeed(channelId);
  }, [channelId, auth, loadFeed]);

  /* ---------- 切频道自动选中本频道第一条未完成清单 ---------- */
  useEffect(() => {
    if (channelId == null || checklist.length === 0) return;
    if (autoSelChannelRef.current === channelId) return;
    autoSelChannelRef.current = channelId;
    const first = checklist.find((c) => c.channel_id === channelId && c.status !== 'done');
    setSelectedCheckId(first ? first.id : null);
  }, [channelId, checklist]);

  /* ---------- 群聊自动滚到底 ---------- */
  const feedLen = feed.length;
  const lastFeedKey = feedLen ? `${feed[feedLen - 1].kind}-${feed[feedLen - 1].id}-${(feed[feedLen - 1] as Task).status || ''}` : '';
  useEffect(() => {
    const el = feedRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lastFeedKey, channelId]);

  const channel = channels.find((c) => c.id === channelId) || null;
  const selectedCheck = checklist.find((c) => c.id === selectedCheckId) || null;
  const dispatchChecklist = async (item: ChecklistItem, agentId: number) => {
    const targetChannelId = item.channel_id ?? channel?.id;
    if (!targetChannelId) return notify('先选频道', true);
    await api.createTask({ channel_id: targetChannelId, title: item.title.slice(0, 80), body: item.title + (item.note ? `\n\n【上下文】\n${item.note}` : ''),
      assign_mode: agentId > 0 ? 'mention' : 'auto',
      agent_id: agentId > 0 ? agentId : undefined,
      use_channel_default: agentId === -1 });
    await api.updateChecklist(item.id, { title: item.title, status: 'doing' });
    notify('已下发为任务'); void loadAll();
  };
  const checklistByChannel = useMemo(() => {
    const m = new Map<number, number>();
    for (const c of checklist) {
      if (c.status !== 'done' && c.channel_id != null) m.set(c.channel_id, (m.get(c.channel_id) || 0) + 1);
    }
    return m;
  }, [checklist]);
  const pendingByChannel = useMemo(() => {
    const m = new Map<number, number>();
    for (const t of allTasks) {
      if (ACTIVE_STATUSES.includes(t.status)) m.set(t.channel_id, (m.get(t.channel_id) || 0) + 1);
    }
    return m;
  }, [allTasks]);

  if (auth !== 'ready') {
    return (
      <AuthScreen
        state={auth}
        notify={notify}
        toast={toast}
        onDone={async () => {
          await loadAll();
          setAuth('ready');
        }}
        onRetry={() => window.location.reload()}
      />
    );
  }

  const onlineCount = agents.filter((a) => a.enabled && healthDot(a).cls === 'dot-on').length;

  return (
    <div className="layout">
      {/* ---------- 顶栏 ---------- */}
      <header className="topbar">
        <button className="icon-btn only-mobile" onClick={() => setSidebarOpen(true)} aria-label="打开频道与成员">☰</button>
        <div className="brand">
          <span className="brand-mark">⚔</span>
          <span className="brand-name">Agent军团工作台</span>
          <span className={`conn-dot ${sseOn ? 'conn-on' : 'conn-off'}`} title={sseOn ? '实时连接正常' : '实时连接断开，轮询兜底中'} />
        </div>
        <div className="stats-bar">
          <Stat label="今日完成" value={stats?.today_done ?? 0} cls="stat-done" active={statusFilter === 'done'} onClick={() => setStatusFilter(statusFilter === 'done' ? '' : 'done')} />
          <Stat label="运行中" value={stats?.running ?? 0} cls="stat-running" active={statusFilter === 'running'} onClick={() => setStatusFilter(statusFilter === 'running' ? '' : 'running')} />
          <Stat label="排队" value={stats?.queued ?? 0} cls="stat-queued" active={statusFilter === 'queued'} onClick={() => setStatusFilter(statusFilter === 'queued' ? '' : 'queued')} />
          <Stat label="待审批" value={stats?.pending_approval ?? 0} cls="stat-approval" highlight={(stats?.pending_approval ?? 0) > 0} active={statusFilter === 'pending_approval'} onClick={() => setStatusFilter(statusFilter === 'pending_approval' ? '' : 'pending_approval')} />
          <Stat label="成员在线" value={`${onlineCount}/${agents.length}`} cls="stat-agents" onClick={() => setAgentMgrOpen(true)} />
        </div>
        <div className="top-actions">
          <button className="btn btn-sm" onClick={() => setAgentMgrOpen(true)}>🤖 智能体管理</button>
          <button className="icon-btn" title="后端地址与账号设置" onClick={() => setSettingsOpen(true)}>⚙</button>
        </div>
      </header>

      <div className="main">
        {/* ---------- 左侧：频道 + 成员 ---------- */}
        <aside className={`sidebar ${sidebarOpen ? 'sidebar-open' : ''}`}>
          <div className="sidebar-head only-mobile">
            <span>频道与成员</span>
            <button className="icon-btn" onClick={() => setSidebarOpen(false)}>✕</button>
          </div>
          <div className="side-section-title">
            <button className="fold-btn" onClick={() => toggleFold('channels')}>{fold.channels ? '▸' : '▾'} 频道（{channels.length}）</button>
            <button className="link-btn" onClick={() => setChannelMgrOpen(true)}>管理</button>
          </div>
          {!fold.channels && (<nav className="channel-list">
            {channels.map((c) => (
              <button
                key={c.id}
                className={`channel-item ${c.id === channelId ? 'channel-active' : ''}`}
                onClick={() => {
                  setChannelId(c.id);
                  setSidebarOpen(false);
                }}
              >
                <span className="channel-icon">{c.icon || '💬'}</span>
                <span className="channel-name">{c.name}</span>
                {(checklistByChannel.get(c.id) || 0) > 0 && (
                  <span className="channel-check-badge" title="本频道常态清单待办">📌{checklistByChannel.get(c.id)}</span>
                )}
                {(pendingByChannel.get(c.id) || 0) > 0 && (
                  <span className="channel-badge">{pendingByChannel.get(c.id)}</span>
                )}
              </button>
            ))}
            {channels.length === 0 && <div className="empty-hint">暂无频道</div>}
          </nav>)}

          <div className="side-section-title">
            <button className="fold-btn" onClick={() => toggleFold('agents')}>{fold.agents ? '▸' : '▾'} 军团成员（{agents.length}）</button>
            <button className="link-btn" onClick={() => setAgentMgrOpen(true)}>管理</button>
          </div>
          {!fold.agents && (<div className="member-list">
            {agents.map((a) => {
              const dot = healthDot(a);
              return (
                <div key={a.id} className={`member-item ${a.enabled ? '' : 'member-disabled'}`} title={a.role || ''}>
                  <div className="member-avatar-wrap">
                    <Avatar name={a.name} size={32} />
                    <span className={`dot dot-abs ${dot.cls}`} title={dot.label} />
                  </div>
                  <div className="member-info">
                    <div className="member-name">
                      {a.name}
                      {(a.running ?? 0) > 0 && <span className="running-chip">▶ {a.running}</span>}
                    </div>
                    <div className="member-role">{a.role || dot.label}</div>
                    <div className="tag-row">
                      {(a.tags || []).slice(0, 4).map((t) => <span key={t} className="tag-chip">{t}</span>)}
                    </div>
                  </div>
                </div>
              );
            })}
            {agents.length === 0 && <div className="empty-hint">还没有成员，点「智能体管理」接入。</div>}
          </div>)}

          <div className="side-section-title">
            <button className="fold-btn" onClick={() => toggleFold('checklist')}>{fold.checklist ? '▸' : '▾'} 📌 常态清单{channel ? `·${channel.name}` : ''}（{checklist.filter((c) => c.status !== 'done' && (c.channel_id == null || c.channel_id === channelId)).length} 待办）</button>
            <span>
              <button className="link-btn" onClick={async () => {
                if (!window.confirm('清空常态清单（进行中的保留）？')) return;
                await api.clearChecklist(); void loadAll();
              }}>清空</button><span style={{ margin: "0 4px" }} />
              <button className="link-btn" onClick={() => setImportOpen(true)}>导入</button>
            </span>
          </div>
          {!fold.checklist && (<ChecklistPanel agents={agents} channels={channels} channelId={channelId} items={checklist} notify={notify} onChanged={() => void loadAll()}
            selectedId={selectedCheckId} dispatchTo={dispatchTo} setDispatchTo={setDispatchTo}
            onSelect={(id) => { setSelectedCheckId(id); setSidebarOpen(false); }}
            onDispatch={dispatchChecklist} />)}
          <div className="side-section-title">
            <button className="fold-btn" onClick={() => setSkillMgrOpen(true)}>🧩 技能库（{skills.length}）</button>
            <button className="link-btn" onClick={() => setSkillMgrOpen(true)}>管理</button>
          </div>
        </aside>
        {sidebarOpen && <div className="sidebar-mask only-mobile" onClick={() => setSidebarOpen(false)} />}

        {/* ---------- 中间：群聊流 ---------- */}
        <section className="chat">
          <div className="chat-head">
            <span className="chat-title">{channel ? `${channel.icon || '💬'} ${channel.name}` : '选择频道'}</span>
            {channel?.default_agent_id ? (
              <span className="chat-tags">默认成员：<span className="tag-chip">{agents.find((a) => a.id === channel.default_agent_id)?.name || channel.default_agent_id}</span></span>
            ) : null}
            {channel?.default_tags && channel.default_tags.length > 0 && (
              <span className="chat-tags">
                默认能力：{channel.default_tags.map((t) => <span key={t} className="tag-chip">{t}</span>)}
              </span>
            )}
            <span className="chat-conn">{sseOn ? '● 实时' : '○ 轮询兜底'}</span>
            {channel && (
              <button className="btn btn-ghost btn-sm" title="清空本频道消息与已结束任务（执行中的保留）"
                onClick={async () => {
                  if (!window.confirm('清空本频道全部消息和已结束任务？执行中的任务保留，此操作不可恢复。')) return;
                  try { await api.clearFeed(channel.id); await loadAll(); notify('已清屏'); }
                  catch (e) { notify(e instanceof Error ? e.message : '清屏失败', true); }
                }}>🧹 清屏</button>
            )}
          </div>

          <div className="feed" ref={feedRef}>
            {statusFilter && (
              <div className="filter-bar">只看「{{ done: '今日完成', running: '运行中', queued: '排队', pending_approval: '待审批' }[statusFilter] || statusFilter}」任务
                <button className="link-btn" onClick={() => setStatusFilter('')}>清除筛选 ✕</button>
              </div>
            )}
            {feed.filter((item) => !statusFilter || (item.kind === 'task' && (statusFilter === 'running'
              ? ['claimed', 'running'].includes(item.status)
              : item.status === statusFilter))).map((item) =>
              item.kind === 'message' ? (
                <MessageRow key={`m-${item.id}`} item={item} />
              ) : (
                <div key={`t-${item.id}`} className="feed-task-line">
                  <span className="feed-task-badge">📋 任务 #{item.id}</span>
                  <span className="feed-task-title">{item.title}</span>
                  <span className="feed-task-meta">{item.agent_name ? `→ ${item.agent_name}` : ''} · 产出看右侧 →</span>
                </div>
              ),
            )}
            {feed.length === 0 && (
              <div className="empty-feed">
                <div className="empty-feed-icon">⚔</div>
                <p>军团待命。总领导，在下方下发第一个任务——</p>
                <p className="empty-feed-sub">切到「发任务」，智能体会按角色与能力自动认领；也可以 @ 指定某位成员。</p>
              </div>
            )}
          </div>

          {channel && (
            <Composer
              channel={channel}
              agents={agents}
              notify={notify}
              onSent={() => void loadAll()}
            />
          )}
        </section>

        <div className="board-splitter" title="拖动调整左右宽度" onPointerDown={dragBoard} />
        <aside className={`board ${selectedCheck ? 'board-has-detail' : ''}`} style={{ width: boardW }}>
          <div className="board-head">
            <span>{selectedCheck ? '📌 常态任务详情' : '📊 任务进度'}</span>
            {selectedCheck
              ? <button className="link-btn" onClick={() => setSelectedCheckId(null)}>✕ 回任务看板</button>
              : <span className="board-live">● 实时</span>}
          </div>
          {selectedCheck ? (
            <ChecklistDetail item={selectedCheck} channels={channels} agents={agents}
              siblings={checklist.filter((c) => c.channel_id != null && c.channel_id === selectedCheck.channel_id)}
              dispatchTo={dispatchTo} setDispatchTo={setDispatchTo}
              onSelect={setSelectedCheckId} onClose={() => setSelectedCheckId(null)}
              onDispatch={dispatchChecklist} onChanged={() => void loadAll()} notify={notify} />
          ) : (
            <TaskBoard tasks={allTasks} channels={channels} agents={agents}
              onChanged={() => void loadAll()} notify={notify}
              onJump={(cid) => { setChannelId(cid); void loadFeed(cid); }} />
          )}
        </aside>
      </div>

      {channelMgrOpen && (
        <ChannelManager channels={channels} skills={skills} agents={agents} onClose={() => setChannelMgrOpen(false)} onChanged={() => void loadAll()} notify={notify} />
      )}
      {agentMgrOpen && (
        <AgentManager agents={agents} skills={skills} onClose={() => setAgentMgrOpen(false)} onChanged={() => void loadAll()} notify={notify} />
      )}
      {settingsOpen && (
        <SettingsModal
          onClose={() => setSettingsOpen(false)}
          notify={notify}
          onLogout={() => {
            setToken('');
            setSettingsOpen(false);
            setAuth('login');
          }}
        />
      )}
      {skillMgrOpen && (
        <SkillManager skills={skills} onClose={() => setSkillMgrOpen(false)}
          onChanged={() => void loadAll()} notify={notify} />
      )}
      {importOpen && (
        <ImportModal channels={channels} channelId={channelId} notify={notify}
          onClose={() => setImportOpen(false)} onDone={() => { setImportOpen(false); void loadAll(); }} />
      )}
      {toast && <div className={`toast ${toast.err ? 'toast-err' : ''}`}>{toast.msg}</div>}
    </div>
  );
}


const BOARD_GROUPS: { key: string; label: string; statuses: string[] }[] = [
  { key: 'approval', label: '⏳ 待审批', statuses: ['pending_approval'] },
  { key: 'running', label: '🔄 运行中', statuses: ['claimed', 'running'] },
  { key: 'queued', label: '🕐 排队', statuses: ['queued'] },
  { key: 'review', label: '👀 待验收', statuses: ['review'] },
  { key: 'blocked', label: '⚠ 阻塞/失败', statuses: ['blocked', 'failed'] },
  { key: 'done', label: '✅ 已完成', statuses: ['done', 'cancelled'] },
];

function TaskBoard({ tasks, channels, agents, onJump, onChanged, notify }: {
  tasks: Task[]; channels: Channel[]; agents: Agent[];
  onJump: (cid: number) => void; onChanged: () => void;
  notify: (m: string, e?: boolean) => void;
}) {
  const sorted = [...tasks].sort((a, b) => b.id - a.id);
  if (sorted.length === 0) return <div className="board-empty">暂无任务，下发后产出和进度在这里实时显示</div>;
  return (
    <div className="board-body">
      {BOARD_GROUPS.map((g) => {
        const items = sorted.filter((t) => g.statuses.includes(t.status)).slice(0, g.key === 'done' ? 10 : 30);
        if (items.length === 0) return null;
        return (
          <div key={g.key} className="board-group">
            <div className="board-group-title">{g.label} <span>{items.length}</span></div>
            {items.map((t) => (
              <div key={t.id} className="board-card" onDoubleClick={() => onJump(t.channel_id)}>
                <div className="board-card-channel">{channels.find((c) => c.id === t.channel_id)?.name || ''}</div>
                <TaskCard task={t} agents={agents} onChanged={onChanged} notify={notify} />
              </div>
            ))}
          </div>
        );
      })}
    </div>
  );
}


function ChecklistPanel({ agents, channels, channelId, items, notify, onChanged, onDispatch, selectedId, onSelect, dispatchTo, setDispatchTo }: {
  agents: Agent[]; channels: Channel[]; channelId: number | null; items: ChecklistItem[];
  notify: (m: string, e?: boolean) => void;
  onChanged: () => void; onDispatch: (i: ChecklistItem, agentId: number) => Promise<void>;
  selectedId: number | null; onSelect: (id: number) => void;
  dispatchTo: number; setDispatchTo: (v: number) => void;
}) {
  const [draft, setDraft] = useState('');
  const mine = items.filter((i) => i.channel_id != null && i.channel_id === channelId);
  const unassigned = items.filter((i) => i.channel_id == null);
  async function add() {
    if (!draft.trim()) return;
    try { await api.addChecklist(draft.trim(), channelId); setDraft(''); onChanged(); }
    catch (e) { notify(e instanceof Error ? e.message : '添加失败', true); }
  }
  const renderItem = (i: ChecklistItem) => (
    <div key={i.id} className={`check-item ${i.status === 'done' ? 'check-done' : ''} ${i.id === selectedId ? 'check-selected' : ''}`}>
      <input type="checkbox" checked={i.status === 'done'}
        onChange={async (e) => { await api.updateChecklist(i.id, { status: e.target.checked ? 'done' : 'todo' }); onChanged(); }} />
      <span className="check-title" title="点击在右侧看详情"
        onClick={() => onSelect(i.id)} style={{ cursor: 'pointer' }}>
        {i.status === 'doing' ? '🔄 ' : ''}{i.title}{i.note ? ' ▸' : ''}
      </span>
      <select className="check-channel" title="归属频道" value={i.channel_id ?? 0}
        onChange={async (e) => {
          const v = Number(e.target.value);
          await api.updateChecklist(i.id, { channel_id: v === 0 ? null : v });
          onChanged();
        }}>
        <option value={0}>未归属</option>
        {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
      {i.status !== 'done' && <button className="link-btn" title="下发为任务" onClick={() => void onDispatch(i, dispatchTo)}>下发</button>}
      <button className="link-btn check-del" title="删除"
        onClick={async () => { await api.deleteChecklist(i.id); onChanged(); }}>✕</button>
    </div>
  );
  return (
    <div className="checklist">
      <label className="check-dispatch-to">下发给
        <select value={dispatchTo} onChange={(e) => setDispatchTo(Number(e.target.value))}>
          <option value={-1}>跟随频道默认成员</option>
          <option value={0}>自动认领</option>
          {agents.filter((a) => a.enabled).map((a) => (
            <option key={a.id} value={a.id}>{a.name}</option>
          ))}
        </select>
      </label>
      {mine.map(renderItem)}
      {mine.length === 0 && <div className="empty-hint">本频道暂无清单，下面加一条或点「导入」</div>}
      {unassigned.length > 0 && (
        <>
          <div className="check-section">未归属（{unassigned.length}）· 用每条右侧下拉划分到频道</div>
          {unassigned.map(renderItem)}
        </>
      )}
      <div className="check-add">
        <input value={draft} placeholder="加一条到本频道清单…" onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') void add(); }} />
        <button className="btn btn-sm" onClick={() => void add()}>加</button>
      </div>
    </div>
  );
}


/* ---------------- 常态清单详情卡 ---------------- */

const NOTE_HEADINGS = ['背景', '状态', '规矩', '下一步', '目标', '范围', '交付物', '验收标准', '限制', '备注', '上下文', '进度', '问题', '来源'];

function parseNote(note: string): { title: string; body: string }[] {
  const sections: { title: string; body: string[] }[] = [];
  let cur: { title: string; body: string[] } | null = null;
  for (const raw of note.split('\n')) {
    const line = raw.trim();
    const bracket = line.match(/^【([^】]+)】\s*(.*)$/);
    const md = line.match(/^#{1,3}\s+(.+)$/);
    const plain = line.match(/^([^：:\s]{2,8})[：:]\s*(.*)$/);
    let title = '';
    let rest = '';
    if (bracket) { title = bracket[1]; rest = bracket[2]; }
    else if (md) { title = md[1].trim(); }
    else if (plain && NOTE_HEADINGS.includes(plain[1])) { title = plain[1]; rest = plain[2]; }
    if (title) {
      cur = { title, body: rest ? [rest] : [] };
      sections.push(cur);
    } else if (line) {
      if (!cur) { cur = { title: '上下文', body: [] }; sections.push(cur); }
      cur.body.push(line);
    }
  }
  return sections.map((x) => ({ title: x.title, body: x.body.join('\n') })).filter((x) => x.body || x.title !== '上下文');
}

function ChecklistDetail({ item, channels, agents, siblings, dispatchTo, setDispatchTo, onSelect, onClose, onDispatch, onChanged, notify }: {
  item: ChecklistItem; channels: Channel[]; agents: Agent[]; siblings: ChecklistItem[];
  dispatchTo: number; setDispatchTo: (v: number) => void;
  onSelect: (id: number) => void; onClose: () => void;
  onDispatch: (i: ChecklistItem, agentId: number) => Promise<void>;
  onChanged: () => void; notify: (m: string, e?: boolean) => void;
}) {
  const ch = channels.find((c) => c.id === item.channel_id) || null;
  const statusLabel = { todo: '待办', doing: '🔄 进行中', done: '✅ 已完成' }[item.status];
  const sections = item.note ? parseNote(item.note) : [];
  return (
    <div className="board-body check-detail">
      <h2 className="check-detail-title">{item.title}</h2>
      <div className="check-detail-meta">
        <span className="tag-chip">{ch ? `${ch.icon || '💬'} ${ch.name}` : '未归属'}</span>
        <span className="tag-chip">{statusLabel}</span>
        {item.source && <span className="tag-chip">来源：{item.source}</span>}
      </div>
      {sections.length > 0 ? sections.map((sec, idx) => (
        <div key={idx} className="check-detail-sec">
          <div className="check-detail-sec-title">{sec.title}</div>
          <div className="check-detail-sec-body">{sec.body}</div>
        </div>
      )) : <div className="board-empty">暂无上下文记录。点「下发」派给成员，或在清单里补充背景。</div>}
      <div className="check-detail-actions">
        <label className="check-label">
          <input type="checkbox" checked={item.status === 'done'}
            onChange={async (e) => {
              await api.updateChecklist(item.id, { status: e.target.checked ? 'done' : 'todo' });
              notify(e.target.checked ? '已标记完成' : '已恢复待办'); onChanged();
            }} />
          标记完成
        </label>
        <label className="check-detail-field">归属频道
          <select value={item.channel_id ?? 0}
            onChange={async (e) => {
              const v = Number(e.target.value);
              await api.updateChecklist(item.id, { channel_id: v === 0 ? null : v });
              onChanged();
            }}>
            <option value={0}>未归属</option>
            {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label className="check-detail-field">下发给
          <select value={dispatchTo} onChange={(e) => setDispatchTo(Number(e.target.value))}>
            <option value={-1}>跟随频道默认成员</option>
            <option value={0}>自动认领</option>
            {agents.filter((a) => a.enabled).map((a) => (
              <option key={a.id} value={a.id}>{a.name}</option>
            ))}
          </select>
        </label>
        <button className="btn btn-primary" disabled={item.status === 'done'}
          onClick={() => void onDispatch(item, dispatchTo)}>
          {item.status === 'done' ? '已完成' : '📋 下发为任务'}
        </button>
        <button className="btn btn-ghost" onClick={onClose}>回任务看板</button>
      </div>
      {siblings.length > 1 && (
        <div className="check-detail-siblings">
          <div className="board-group-title">本频道清单（{siblings.length}）</div>
          {siblings.map((sib) => (
            <button key={sib.id}
              className={`check-sibling ${sib.id === item.id ? 'check-sibling-on' : ''} ${sib.status === 'done' ? 'check-done' : ''}`}
              onClick={() => onSelect(sib.id)}>
              {sib.status === 'doing' ? '🔄 ' : sib.status === 'done' ? '✅ ' : '📌 '}{sib.title}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function ImportModal({ channels, channelId, notify, onClose, onDone }: {
  channels: Channel[]; channelId: number | null;
  notify: (m: string, e?: boolean) => void; onClose: () => void; onDone: () => void;
}) {
  const [text, setText] = useState('');
  const [target, setTarget] = useState<'checklist' | 'tasks'>('checklist');
  const [cid, setCid] = useState<number | undefined>(channelId ?? undefined);
  const [busy, setBusy] = useState(false);
  async function submit() {
    if (!text.trim()) return notify('先粘贴内容或选文件', true);
    setBusy(true);
    try {
      const r = await api.importItems({ text, target, channel_id: cid, source: '外部导入' });
      notify(`已导入 ${r.created} 条到${target === 'tasks' ? '任务' : '常态清单'}`);
      onDone();
    } catch (e) { notify(e instanceof Error ? e.message : '导入失败', true); }
    finally { setBusy(false); }
  }
  return (
    <Modal title="导入任务 / 回话" onClose={onClose}>
      <p className="modal-hint">把其他工具导出的任务清单、聊天回话粘贴进来（每行一条，列表符号会自动去掉；也支持 JSON 数组），或选 .md/.txt/.json 文件。</p>
      <label>内容
        <textarea rows={9} value={text} onChange={(e) => setText(e.target.value)}
          placeholder={'- 修复登录 bug\n- [ ] 写周报\n1. 更新容器镜像'} />
      </label>
      <label className="btn btn-ghost btn-sm" style={{ alignSelf: 'flex-start' }}>
        📁 选文件
        <input type="file" accept=".md,.txt,.json,.csv" hidden
          onChange={async (e) => { const f = e.target.files?.[0]; if (f) setText(await f.text()); }} />
      </label>
      <div className="form-row">
        <label>导入到
          <select value={target} onChange={(e) => setTarget(e.target.value as 'checklist' | 'tasks')}>
            <option value="checklist">常态清单（先存着，逐条下发）</option>
            <option value="tasks">直接建任务（自动认领）</option>
          </select>
        </label>
        <label>{target === 'tasks' ? '频道' : '归属频道'}
          <select value={cid ?? 0} onChange={(e) => setCid(Number(e.target.value) || undefined)}>
            {target === 'checklist' && <option value={0}>未归属</option>}
            {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
      </div>
      <div className="form-actions">
        <button className="btn" onClick={onClose}>取消</button>
        <button className="btn btn-primary" disabled={busy} onClick={() => void submit()}>{busy ? '导入中…' : '导入'}</button>
      </div>
    </Modal>
  );
}

function Stat({ label, value, cls, highlight, active, onClick }: { label: string; value: number | string; cls: string; highlight?: boolean; active?: boolean; onClick?: () => void }) {
  return (
    <button type="button" title="点击筛选对应任务，再点取消" onClick={onClick}
      className={`stat ${cls} ${highlight ? 'stat-highlight' : ''} ${active ? 'stat-active' : ''}`}>
      <span className="stat-value">{value}</span>
      <span className="stat-label">{label}</span>
    </button>
  );
}

function MessageRow({ item }: { item: Extract<FeedItem, { kind: 'message' }> }) {
  if (item.author_type === 'system') {
    return (
      <div className="msg-system">
        <span>{item.body}</span>
        <span className="msg-time">{fmtTime(item.created_at)}</span>
      </div>
    );
  }
  const isLeader = item.author_type === 'leader';
  const name = item.author_name || (isLeader ? '总领导' : '智能体');
  return (
    <div className={`msg-row ${isLeader ? 'msg-leader' : ''}`}>
      <Avatar name={isLeader ? '总' : name} />
      <div className="msg-main">
        <div className="msg-head">
          <span className="msg-name">{isLeader ? '👑 总领导' : name}</span>
          <span className="msg-time">{fmtTime(item.created_at)}</span>
        </div>
        <div className="msg-bubble">{item.body}</div>
      </div>
    </div>
  );
}

/* ---------------- 输入区 ---------------- */

function Composer({ channel, agents, notify, onSent }: {
  channel: Channel;
  agents: Agent[];
  notify: (m: string, e?: boolean) => void;
  onSent: () => void;
}) {
  const [mode, setMode] = useState<'message' | 'task'>('task');
  const [text, setText] = useState('');
  const [mention, setMention] = useState<Agent | null>(null);
  const [mentionQuery, setMentionQuery] = useState<string | null>(null);
  const [assignMode, setAssignMode] = useState<'auto' | 'mention' | 'broadcast'>('auto');
  const [priority, setPriority] = useState('normal');
  const [needsApproval, setNeedsApproval] = useState(false);
  const [autoAccept, setAutoAccept] = useState(false);
  const [selectedTags, setSelectedTags] = useState<string[]>(channel.default_tags || []);
  const [sending, setSending] = useState(false);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const taRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    setSelectedTags(channel.default_tags || []);
  }, [channel.id, channel.default_tags]);

  const tagPool = useMemo(() => {
    const s = new Set<string>(channel.default_tags || []);
    agents.forEach((a) => (a.tags || []).forEach((t) => s.add(t)));
    return [...s];
  }, [channel.default_tags, agents]);

  const mentionCandidates = useMemo(() => {
    if (mentionQuery == null) return [];
    const q = mentionQuery.toLowerCase();
    return agents.filter((a) => a.enabled && a.name.toLowerCase().includes(q)).slice(0, 20);
  }, [mentionQuery, agents]);

  function onTextChange(v: string) {
    setText(v);
    const m = v.match(/@([^\s@]*)$/);
    setMentionQuery(m ? m[1] : null);
  }

  function pickMention(a: Agent) {
    setText((v) => v.replace(/@[^\s@]*$/, `@${a.name} `));
    setMention(a);
    setAssignMode('mention');
    if (mode === 'message') setMode('task');
    setMentionQuery(null);
    taRef.current?.focus();
  }

  async function addFiles(files: FileList | File[]) {
    const list = Array.from(files);
    if (!list.length) return;
    setUploading(true);
    try {
      for (const f of list) {
        const att = await api.upload(f);
        setAttachments((v) => [...v, att]);
      }
    } catch (e) { notify(e instanceof Error ? e.message : '上传失败', true); }
    finally { setUploading(false); }
  }

  async function send() {
    const body = text.trim();
    if ((!body && attachments.length === 0) || sending) return;
    setSending(true);
    try {
      if (mode === 'message') {
        await api.sendMessage(channel.id, body, attachments);
      } else {
        const title = body.split('\n')[0].slice(0, 80);
        // 手打 @成员名 也算指定，不依赖弹窗点选
        const typed = agents
          .filter((a) => a.enabled && body.includes(`@${a.name}`))
          .sort((a, b) => b.name.length - a.name.length)[0];
        const effMode = assignMode === 'auto' && typed ? 'mention' : assignMode;
        const effAgent = effMode === 'mention' ? (mention || typed) : null;
        await api.createTask({
          channel_id: channel.id,
          title,
          body,
          tags: selectedTags,
          priority,
          assign_mode: effMode,
          agent_id: effAgent?.id,
          needs_approval: needsApproval,
          attachments,
          auto_accept: autoAccept,
        });
        if (assignMode === 'mention' && !mention) {
          notify('已发任务，但未选 @ 成员，后端可能按自动认领处理', true);
        } else {
          notify(needsApproval ? '任务已提交，等待审批后派发' : '任务已下发，等待认领');
        }
      }
      setText('');
      setAttachments([]);
      setMention(null);
      setAssignMode('auto');
      setNeedsApproval(false);
      onSent();
    } catch (e) {
      notify(e instanceof Error ? e.message : '发送失败', true);
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="composer">
      {mentionQuery != null && mentionCandidates.length > 0 && (
        <div className="mention-popup">
          <div className="mention-title">@ 指定成员执行</div>
          {mentionCandidates.map((a) => (
            <button key={a.id} className="mention-item" onMouseDown={(e) => { e.preventDefault(); pickMention(a); }}>
              <Avatar name={a.name} size={26} />
              <span className={`dot ${healthDot(a).cls}`} />
              <span className="mention-name">{a.name}</span>
              <span className="mention-role">{a.role || ''}</span>
            </button>
          ))}
        </div>
      )}

      <div className="composer-bar">
        <div className="mode-switch">
          <button className={mode === 'message' ? 'mode-on' : ''} onClick={() => setMode('message')}>💬 发言</button>
          <button className={mode === 'task' ? 'mode-on' : ''} onClick={() => setMode('task')}>📋 发任务</button>
        </div>
        {mode === 'task' && (
          <>
            <select value={assignMode} onChange={(e) => setAssignMode(e.target.value as typeof assignMode)} title="派发方式">
              <option value="auto">自动认领</option>
              <option value="mention">@ 指定{mention ? `：${mention.name}` : ''}</option>
              <option value="broadcast">广播赛马</option>
            </select>
            <select value={priority} onChange={(e) => setPriority(e.target.value)} title="优先级">
              <option value="low">低优先级</option>
              <option value="normal">普通</option>
              <option value="high">高优先级</option>
              <option value="urgent">紧急</option>
            </select>
            <label className="approval-check" title="对外发布/付款/删数据等红线动作，批准后才派发">
              <input type="checkbox" checked={needsApproval} onChange={(e) => setNeedsApproval(e.target.checked)} />
              需审批
            </label>
            <label className="approval-check" title="完成后直接算完成，不用点验收通过">
              <input type="checkbox" checked={autoAccept} onChange={(e) => setAutoAccept(e.target.checked)} />
              免验收
            </label>
          </>
        )}
      </div>

      {mode === 'task' && tagPool.length > 0 && (
        <div className="composer-tags">
          <span className="composer-tags-label">能力要求：</span>
          {tagPool.map((t) => (
            <button
              key={t}
              className={`tag-toggle ${selectedTags.includes(t) ? 'tag-on' : ''}`}
              onClick={() => setSelectedTags((s) => (s.includes(t) ? s.filter((x) => x !== t) : [...s, t]))}
            >
              {t}
            </button>
          ))}
        </div>
      )}

      {attachments.length > 0 && (
        <div className="attach-bar">
          {attachments.map((a, i) => (
            <span key={i} className="attach-chip">
              {/\.(png|jpe?g|webp|gif)$/i.test(a.url) ? <img src={fileUrl(a.url)} alt={a.name} /> : '📎'} {a.name}
              <button onClick={() => setAttachments((v) => v.filter((_, j) => j !== i))}>✕</button>
            </span>
          ))}
        </div>
      )}
      <div className="composer-input-row"
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => { e.preventDefault(); void addFiles(e.dataTransfer.files); }}>
        <label className="btn btn-ghost btn-attach" title="添加图片/文件附件（也可粘贴或拖拽）">
          {uploading ? '⏳' : '📎'}
          <input type="file" multiple hidden onChange={(e) => { if (e.target.files) void addFiles(e.target.files); e.target.value = ''; }} />
        </label>
        <textarea
          ref={taRef}
          value={text}
          rows={2}
          placeholder={
            mode === 'task'
              ? `在「${channel.name}」下发任务… 输入 @ 可指定成员，回车发送，Shift+回车换行`
              : `在「${channel.name}」发言… 回车发送`
          }
          onChange={(e) => onTextChange(e.target.value)}
          onPaste={(e) => { if (e.clipboardData.files.length) { e.preventDefault(); void addFiles(e.clipboardData.files); } }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && mentionQuery == null) {
              e.preventDefault();
              void send();
            }
            if (e.key === 'Escape') setMentionQuery(null);
          }}
        />
        <button className="btn btn-primary btn-send" disabled={sending || uploading || (!text.trim() && attachments.length === 0)} onClick={() => void send()}>
          {sending ? '发送中…' : mode === 'task' ? '下发任务' : '发送'}
        </button>
      </div>
    </div>
  );
}

/* ---------------- 登录 / 首次设置 / 设置 ---------------- */

function AuthScreen({ state, onDone, onRetry, notify, toast }: {
  state: AuthState;
  onDone: () => Promise<void>;
  onRetry: () => void;
  notify: (m: string, e?: boolean) => void;
  toast: { msg: string; err?: boolean } | null;
}) {
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [serverUrl, setServerUrlState] = useState(getServerUrl());
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (!password) return notify('请输入密码', true);
    setServerUrl(serverUrl);
    setBusy(true);
    try {
      if (state === 'setup') {
        if (password.length < 6) return notify('密码至少 6 位', true);
        if (password !== confirm) return notify('两次密码不一致', true);
        const r = await api.setup(password);
        if (r.token) setToken(r.token);
        else {
          const login = await api.login(password);
          setToken(login.token);
        }
        notify('总领导密码已设置，欢迎入驻指挥台');
      } else {
        const { token } = await api.login(password);
        setToken(token);
      }
      await onDone();
    } catch (e) {
      notify(e instanceof Error ? e.message : '失败，请重试', true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand">⚔</div>
        <h1>Agent军团工作台</h1>
        <p className="auth-sub">Magnet Legion Workbench · 总指挥入口</p>
        {state === 'checking' && <p className="auth-note">正在连接后端…</p>}
        {state === 'unreachable' && (
          <>
            <p className="auth-note auth-err">连不上后端。PC/安卓壳请填后端地址（局域网 / Tailscale / NetBird）；容器 Web 版留空走同源。</p>
            <label className="auth-field">后端地址
              <input value={serverUrl} onChange={(e) => setServerUrlState(e.target.value)} placeholder="如 http://<服务器地址>:39291" />
            </label>
            <button className="btn btn-primary btn-block" onClick={() => { setServerUrl(serverUrl); onRetry(); }}>保存并重试</button>
          </>
        )}
        {(state === 'setup' || state === 'login') && (
          <>
            <p className="auth-note">{state === 'setup' ? '首次使用：设置总领导登录密码。' : '总领导，请登录。'}</p>
            <label className="auth-field">后端地址（容器 Web 版留空）
              <input value={serverUrl} onChange={(e) => setServerUrlState(e.target.value)} placeholder="留空 = 同源 /api" />
            </label>
            <label className="auth-field">密码
              <input type="password" value={password} autoFocus
                onChange={(e) => setPassword(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && state === 'login' && void submit()} />
            </label>
            {state === 'setup' && (
              <label className="auth-field">确认密码
                <input type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && void submit()} />
              </label>
            )}
            <button className="btn btn-primary btn-block" disabled={busy} onClick={() => void submit()}>
              {busy ? '处理中…' : state === 'setup' ? '设置并进入指挥台' : '登录'}
            </button>
          </>
        )}
      </div>
      {toast && <div className={`toast ${toast.err ? 'toast-err' : ''}`}>{toast.msg}</div>}
    </div>
  );
}

function SettingsModal({ onClose, onLogout, notify }: {
  onClose: () => void;
  onLogout: () => void;
  notify: (m: string, e?: boolean) => void;
}) {
  const [serverUrl, setServerUrlState] = useState(getServerUrl());
  return (
    <Modal title="⚙ 设置" onClose={onClose}>
      <label className="auth-field">后端地址（PC/安卓壳填写；容器 Web 版留空走同源 /api）
        <input value={serverUrl} onChange={(e) => setServerUrlState(e.target.value)} placeholder="如 http://<服务器地址>:39291" />
      </label>
      <p className="modal-note">保存后刷新页面生效。地址存本机 localStorage，不上传。</p>
      <div className="form-actions">
        <button className="btn btn-ghost-danger" onClick={onLogout}>退出登录</button>
        <button className="btn" onClick={onClose}>取消</button>
        <button className="btn btn-primary" onClick={() => {
          setServerUrl(serverUrl);
          notify('已保存，正在刷新…');
          window.setTimeout(() => window.location.reload(), 500);
        }}>保存并刷新</button>
      </div>
    </Modal>
  );
}
