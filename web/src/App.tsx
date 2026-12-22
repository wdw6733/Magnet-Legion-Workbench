import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api, fileUrl, getRole, getServerUrl, getToken, setRole, setServerUrl, setToken, subscribeEvents,
  ApiError, type Agent, type AgentStat, type Attachment, type ChecklistItem, type DailyReport, type BusinessSummary, type LedgerEntry, type MemoryItem, type NotifyFormat, type NotifySettings, type VideoQuota, type DurableException, type PlanItem, type Schedule, type Skill, type Channel, type FeedItem, type Stats, type Task,
} from './api';
import { AgentManager, Avatar, ChannelManager, Modal, SkillManager, TaskCard, fmtTime, fmtWait, healthDot, quotaText } from './components';

type AuthState = 'checking' | 'setup' | 'login' | 'ready' | 'unreachable';

const ACTIVE_STATUSES = ['pending_approval', 'queued', 'claimed', 'awaiting_pmo', 'running', 'review', 'blocked'];

export default function App() {
  const [auth, setAuth] = useState<AuthState>('checking');
  const [channels, setChannels] = useState<Channel[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>('');
  const [allTasks, setAllTasks] = useState<Task[]>([]);
  const [checklist, setChecklist] = useState<ChecklistItem[]>([]);
  const [selectedCheckId, setSelectedCheckId] = useState<number | null>(null);
  const [selectedTaskId, setSelectedTaskId] = useState<number | null>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const [dispatchTo, setDispatchTo] = useState(-1);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [skillMgrOpen, setSkillMgrOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [planOpen, setPlanOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [perfOpen, setPerfOpen] = useState(false);
  const [vquotaOpen, setVquotaOpen] = useState(false);
  const [schedOpen, setSchedOpen] = useState(false);
  const [reportOpen, setReportOpen] = useState(false);
  const [businessOpen, setBusinessOpen] = useState(false);
  const [notifyOpen, setNotifyOpen] = useState(false);
  const [excOpen, setExcOpen] = useState(false);
  const [excCount, setExcCount] = useState<number | null>(null);
  const [showAllMembers, setShowAllMembers] = useState(false);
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
    const [chs, ags, st, tasks, cl, sk, excs] = await Promise.all([
      api.channels(), api.agents(), api.stats().catch(() => null), api.tasks().catch(() => [] as Task[]),
      api.checklist().catch(() => [] as ChecklistItem[]),
      api.skills().catch(() => [] as Skill[]),
      api.durableExceptions().catch(() => null),
    ]);
    setExcCount(excs ? excs.length : null);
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


  /* ---------- 群聊自动滚到底 ---------- */
  const feedLen = feed.length;
  const lastFeedKey = feedLen ? `${feed[feedLen - 1].kind}-${feed[feedLen - 1].id}-${(feed[feedLen - 1] as Task).status || ''}` : '';
  useEffect(() => {
    const el = feedRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lastFeedKey, channelId]);

  const channel = channels.find((c) => c.id === channelId) || null;
  const selectedCheck = checklist.find((c) => c.id === selectedCheckId) || null;
  const selectedTask = allTasks.find((t) => t.id === selectedTaskId) || null;
  /* ---------- 工作台内确认决策 ---------- */
  const decideChecklist = async (item: ChecklistItem, agentId: number, decision: 'do' | 'skip', instruction: string) => {
    const today = new Date();
    const date = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
    const nextStep = (item.note ? parseNote(item.note).find((s) => s.title === '下一步')?.body.trim() : '') || '';
    const custom = instruction.trim();
    if (decision === 'skip') {
      const record = `决策（${date}）：不做/跳过${custom ? `——${custom}` : ''}${nextStep ? `（原下一步：${nextStep}）` : ''}`;
      let note = item.note || '';
      note = /^下一步[：:].*$/m.test(note)
        ? note.replace(/^下一步[：:].*$/m, '下一步：已决定不做，等新指令。')
        : `${note}${note ? '\n' : ''}下一步：已决定不做，等新指令。`;
      note = `${note}\n${record}`;
      await api.updateChecklist(item.id, { note, status: 'todo' });
      notify('已记录决策：不做/跳过'); void loadAll();
      return { record };
    }
    const targetChannelId = item.channel_id ?? channel?.id;
    if (!targetChannelId) { notify('先选频道', true); return undefined; }
    const taskText = custom || nextStep || item.title;
    const task = await api.createTask({ channel_id: targetChannelId,
      title: `${item.title}：${taskText}`.slice(0, 80),
      body: `${taskText}\n\n【上下文】\n${item.note || item.title}`,
      assign_mode: agentId > 0 ? 'mention' : 'auto',
      agent_id: agentId > 0 ? agentId : undefined,
      use_channel_default: agentId === -1,
      checklist_id: item.id });
    const record = `决策（${date}）：就按下一步做——${taskText}（已下发任务 #${task.id}）`;
    const note = `${item.note || ''}${item.note ? '\n' : ''}${record}`;
    await api.updateChecklist(item.id, { note, status: 'doing' });
    notify(`已确认并下发任务 #${task.id}`); void loadAll();
    return { record, taskId: task.id };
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

  const onlineCount = agents.filter((a) => a.enabled && a.presence === 'online').length;
  const standbyCount = agents.filter((a) => a.enabled && a.presence === 'network_standby').length;
  const inHandAgents = agents.filter((a) => (a.running ?? 0) + (a.awaiting ?? 0) > 0);
  const visibleAgents = showAllMembers ? agents : inHandAgents;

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
          <Stat label="待转发" value={stats?.awaiting_pmo ?? 0} cls="stat-awaiting" highlight={(stats?.awaiting_pmo ?? 0) > 0} active={statusFilter === 'awaiting_pmo'} onClick={() => setStatusFilter(statusFilter === 'awaiting_pmo' ? '' : 'awaiting_pmo')} />
          <Stat label="成员状态" value={`${onlineCount}在线·${standbyCount}待命/${agents.length}`} cls="stat-agents" onClick={() => setAgentMgrOpen(true)} />
        </div>
        <div className="top-actions">
          <button className="btn btn-sm" onClick={() => setAgentMgrOpen(true)}>🤖 智能体管理</button>
          <button className="icon-btn" title="后端地址与账号设置" onClick={() => setSettingsOpen(true)}>⚙</button>
        </div>
      </header>
      <nav className="opc-toolbar" aria-label="经营入口">
        <button className="opc-tool" onClick={() => setExcOpen(true)}>📥 例外收件箱{(excCount ?? 0) > 0 && <span className="channel-badge exc-badge">{excCount}</span>}</button>
        <button className="opc-tool" onClick={() => setPerfOpen(true)}>📊 绩效</button>
        <button className="opc-tool" onClick={() => setVquotaOpen(true)}>🎬 视频额度</button>
        <button className="opc-tool" onClick={() => setReportOpen(true)}>📰 每日战报</button>
        <button className="opc-tool" onClick={() => setBusinessOpen(true)}>💼 经营看板</button>
        <button className="opc-tool" onClick={() => setSchedOpen(true)}>⏰ 定时任务</button>
        <button className="opc-tool" onClick={() => setMemoryOpen(true)}>🧠 公司记忆</button>
        <button className="opc-tool" onClick={() => setSkillMgrOpen(true)}>🧩 技能库（{skills.length}）</button>
        <button className="opc-tool" onClick={() => setNotifyOpen(true)}>🔔 通知设置</button>
      </nav>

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
                <span className="channel-name">{c.name}{c.default_agent_id ? <span className="channel-default">默认：{agents.find((a) => a.id === c.default_agent_id)?.name || c.default_agent_id}</span> : null}</span>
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
            <button className="fold-btn" onClick={() => toggleFold('agents')}>{fold.agents ? '▸' : '▾'} 军团成员（在手 {inHandAgents.length}/{agents.length}）</button>
            <button className="link-btn" onClick={() => setAgentMgrOpen(true)}>管理</button>
          </div>
          {!fold.agents && (<div className="member-list">
            {visibleAgents.map((a) => {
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
                    <div className="member-role">{dot.label}{(a.awaiting ?? 0) > 0 ? ` · 待转发 ${a.awaiting}` : ''}{a.role ? ` · ${a.role}` : ''}</div>
                    <div className="tag-row">
                      {(a.tags || []).slice(0, 4).map((t) => <span key={t} className="tag-chip">{t}</span>)}
                    </div>
                  </div>
                </div>
              );
            })}
            {agents.length === 0 && <div className="empty-hint">还没有成员，点「智能体管理」接入。</div>}
            {agents.length > 0 && visibleAgents.length === 0 && <div className="empty-hint">当前没有成员在手任务。</div>}
            {agents.length > inHandAgents.length && (
              <button className="kanban-more" onClick={() => setShowAllMembers((v) => !v)}>
                {showAllMembers ? '只看在手成员' : `展开全部 ${agents.length} 位成员`}
              </button>
            )}
          </div>)}

          <div className="side-section-title">
            <span>📌 常态清单（{checklist.filter((c) => c.status !== 'done').length} 待办 · 已进看板）</span>
            <span>
              <button className="link-btn" onClick={async () => {
                if (!window.confirm('清空常态清单（进行中的保留）？')) return;
                await api.clearChecklist(); void loadAll();
              }}>清空</button><span style={{ margin: "0 4px" }} />
              <button className="link-btn" onClick={() => setImportOpen(true)}>导入</button>
            </span>
          </div>
        </aside>
        {sidebarOpen && <div className="sidebar-mask only-mobile" onClick={() => setSidebarOpen(false)} />}

        {/* ---------- 中间：看板 ---------- */}
        <section className="kanban-wrap">
          <nav className="mobile-channels only-mobile" aria-label="频道切换">
            {channels.map((c) => (
              <button key={c.id} className={`mobile-channel ${c.id === channelId ? 'mobile-channel-on' : ''}`}
                onClick={() => setChannelId(c.id)}>
                {c.icon || '💬'} {c.name}
                {(pendingByChannel.get(c.id) || 0) > 0 && <span className="channel-badge">{pendingByChannel.get(c.id)}</span>}
              </button>
            ))}
          </nav>
          <div className="chat-head">
            <span className="chat-title">{channel ? `${channel.icon || '💬'} ${channel.name}` : '选择频道'}</span>
            {channel?.default_agent_id ? (
              <span className="chat-tags">默认成员：<span className="tag-chip">{agents.find((a) => a.id === channel.default_agent_id)?.name || channel.default_agent_id}</span></span>
            ) : null}
            {channel?.default_tags && channel.default_tags.length > 0 && (
              <span className="chat-tags">默认能力：{channel.default_tags.map((t) => <span key={t} className="tag-chip">{t}</span>)}</span>
            )}
            <span className="chat-conn">{sseOn ? '● 实时' : '○ 轮询兜底'}</span>
            {getRole() === 'guest' && <span className="tag-chip" title="访客只读账号：可浏览全部界面，写操作会被后端拦截">👀 只读访客</span>}
            {channel && (
              <button className="btn btn-primary btn-sm" title="给目标，幕僚长拆解成子任务后确认派发"
                onClick={() => setPlanOpen(true)}>🎯 给目标</button>
            )}
            <button className="btn btn-ghost btn-sm" onClick={() => setChatOpen((v) => !v)}>{chatOpen ? '收起消息' : '💬 频道消息'}</button>
            {channel && (
              <button className="btn btn-ghost btn-sm" title="清空本频道消息与已结束任务（执行中的保留）"
                onClick={async () => {
                  if (!window.confirm('清空本频道全部消息和已结束任务？执行中的任务保留，此操作不可恢复。')) return;
                  try { await api.clearFeed(channel.id); await loadAll(); notify('已清屏'); }
                  catch (e) { notify(e instanceof Error ? e.message : '清屏失败', true); }
                }}>🧹 清屏</button>
            )}
          </div>
          {channel && <Composer channel={channel} agents={agents} notify={notify} onSent={() => void loadAll()} />}
          {statusFilter && (
            <div className="filter-bar">只看「{{ done: '今日完成', running: '运行中', awaiting_pmo: '待PMO互联转发', queued: '排队', pending_approval: '待审批' }[statusFilter] || statusFilter}」任务
              <button className="link-btn" onClick={() => setStatusFilter('')}>清除筛选 ✕</button>
            </div>
          )}
          <Kanban channelId={channelId} checklist={checklist} tasks={allTasks} agents={agents}
            channel={channel} statusFilter={statusFilter} notify={notify}
            onChanged={() => void loadAll()}
            onOpenCheck={(id) => { setSelectedCheckId(id); setSelectedTaskId(null); }}
            onOpenTask={(id) => { setSelectedTaskId(id); setSelectedCheckId(null); }} />
          {chatOpen && (
            <div className="chat-drawer">
              <div className="chat-drawer-head"><span>💬 {channel?.name} 消息</span>
                <button className="icon-btn" onClick={() => setChatOpen(false)}>✕</button></div>
              <div className="feed chat-drawer-feed" ref={feedRef}>
                {feed.map((item) => item.kind === 'message'
                  ? <MessageRow key={`m-${item.id}`} item={item} />
                  : <div key={`t-${item.id}`} className="feed-task-line">
                      <span className="feed-task-badge">📋 任务 #{item.id}</span>
                      <span className="feed-task-title">{item.title}</span>
                      <span className="feed-task-meta">{item.agent_name ? `→ ${item.agent_name}` : ''}</span>
                    </div>)}
                {feed.length === 0 && <div className="empty-hint">暂无消息</div>}
              </div>
            </div>
          )}
        </section>
      </div>

      {(selectedCheck || selectedTask) && (
        <div className="detail-mask" onClick={() => { setSelectedCheckId(null); setSelectedTaskId(null); }}>
          <aside className="detail-drawer" onClick={(e) => e.stopPropagation()}>
            <div className="board-head">
              <span>{selectedCheck ? '📌 常态任务详情' : `📋 任务 #${selectedTask?.id} 详情`}</span>
              <button className="icon-btn" onClick={() => { setSelectedCheckId(null); setSelectedTaskId(null); }}>✕</button>
            </div>
            {selectedCheck ? (
              <ChecklistDetail item={selectedCheck} channels={channels} agents={agents}
                siblings={checklist.filter((c) => c.channel_id != null && c.channel_id === selectedCheck.channel_id)}
                dispatchTo={dispatchTo} setDispatchTo={setDispatchTo}
                onSelect={setSelectedCheckId} onClose={() => setSelectedCheckId(null)}
                onDecide={decideChecklist} onChanged={() => void loadAll()} notify={notify} />
            ) : selectedTask ? (
              <div className="board-body">
                <TaskCard task={selectedTask} agents={agents} onChanged={() => void loadAll()} notify={notify} />
              </div>
            ) : null}
          </aside>
        </div>
      )}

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
      {planOpen && channel && (
        <PlanModal channel={channel} agents={agents} notify={notify}
          onClose={() => setPlanOpen(false)}
          onDone={() => { setPlanOpen(false); void loadAll(); }} />
      )}
      {memoryOpen && (
        <MemoryModal channel={channel} channels={channels} notify={notify}
          onClose={() => setMemoryOpen(false)} />
      )}
      {perfOpen && (
        <PerfModal notify={notify} onClose={() => setPerfOpen(false)} />
      )}
      {vquotaOpen && (
        <VideoQuotaModal notify={notify} onClose={() => setVquotaOpen(false)} />
      )}
      {schedOpen && (
        <ScheduleModal channels={channels} agents={agents} channelId={channelId}
          notify={notify} onClose={() => setSchedOpen(false)}
          onChanged={() => void loadAll()} />
      )}
      {reportOpen && (
        <ReportModal notify={notify} onClose={() => setReportOpen(false)} />
      )}
      {businessOpen && (
        <BusinessModal channels={channels} channelId={channelId}
          notify={notify} onClose={() => setBusinessOpen(false)} />
      )}
      {notifyOpen && (
        <NotifyModal notify={notify} onClose={() => setNotifyOpen(false)} />
      )}
      {excOpen && (
        <ExceptionInboxModal notify={notify} onClose={() => setExcOpen(false)}
          onChanged={() => void loadAll()} />
      )}
      {importOpen && (
        <ImportModal channels={channels} channelId={channelId} notify={notify}
          onClose={() => setImportOpen(false)} onDone={() => { setImportOpen(false); void loadAll(); }} />
      )}
      {toast && <div className={`toast ${toast.err ? 'toast-err' : ''}`}>{toast.msg}</div>}
    </div>
  );
}


/* ---------------- 看板 ---------------- */

type KanbanCol = 'todo' | 'doing' | 'review' | 'done';
const COLS: { key: KanbanCol; label: string }[] = [
  { key: 'todo', label: '📌 待办' },
  { key: 'doing', label: '🔄 进行中' },
  { key: 'review', label: '👀 待验收' },
  { key: 'done', label: '✅ 已完成' },
];
function taskCol(t: Task): KanbanCol {
  if (['queued', 'pending_approval', 'blocked', 'failed'].includes(t.status)) return 'todo';
  if (['claimed', 'awaiting_pmo', 'running'].includes(t.status)) return 'doing';
  if (t.status === 'review') return 'review';
  return 'done';
}
const TASK_BADGE: Record<string, string> = {
  pending_approval: '⏳ 待审批', queued: '🕐 排队', claimed: '已认领', awaiting_pmo: '⏳ 待PMO互联转发', running: '执行中',
  review: '待验收', done: '已完成', blocked: '⚠ 阻塞', failed: '⚠ 失败', cancelled: '已取消',
};

function Kanban({ channelId, checklist, tasks, agents, channel, statusFilter, notify, onChanged, onOpenCheck, onOpenTask }: {
  channelId: number | null; checklist: ChecklistItem[]; tasks: Task[]; agents: Agent[];
  channel: Channel | null; statusFilter: string;
  notify: (m: string, e?: boolean) => void; onChanged: () => void;
  onOpenCheck: (id: number) => void; onOpenTask: (id: number) => void;
}) {
  const [draft, setDraft] = useState('');
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const checks = checklist.filter((c) => c.channel_id === channelId || c.channel_id == null);
  const mine = tasks.filter((t) => t.channel_id === channelId)
    .filter((t) => !statusFilter || (statusFilter === 'running'
      ? ['claimed', 'running'].includes(t.status) : t.status === statusFilter))
    .sort((a, b) => b.id - a.id);
  const defaultName = channel?.default_agent_id
    ? agents.find((a) => a.id === channel.default_agent_id)?.name : null;
  async function add() {
    if (!draft.trim()) return;
    try { await api.addChecklist(draft.trim(), channelId); setDraft(''); onChanged(); }
    catch (e) { notify(e instanceof Error ? e.message : '添加失败', true); }
  }
  return (
    <div className="kanban">
      {COLS.map((col) => {
        const colChecks = checks.filter((c) =>
          col.key === 'todo' ? c.status === 'todo' : col.key === 'doing' ? c.status === 'doing'
          : col.key === 'done' ? c.status === 'done' : false);
        const colTasks = mine.filter((t) => taskCol(t) === col.key).slice(0, col.key === 'done' ? 20 : 50);
        const total = colChecks.length + colTasks.length;
        const open = !!expanded[col.key];
        const LIMIT = 8;
        const shownTasks = open ? colTasks : colTasks.slice(0, LIMIT);
        const shownChecks = open ? colChecks : colChecks.slice(0, Math.max(0, LIMIT - shownTasks.length));
        const hidden = total - shownTasks.length - shownChecks.length;
        return (
          <div key={col.key} className={`kanban-col kanban-${col.key}`}>
            <div className="kanban-col-head">{col.label}<span>{total}</span></div>
            <div className="kanban-col-body">
              {shownTasks.map((t) => (
                <button key={`t${t.id}`} className={`kcard ${['blocked', 'failed'].includes(t.status) || t.waiting_overdue ? 'kcard-bad' : ''}`}
                  onClick={() => onOpenTask(t.id)}>
                  <span className="kcard-title">#{t.id} {t.title}</span>
                  <span className="kcard-meta">
                    <span className="badge st-queued">{TASK_BADGE[t.status] || t.status}</span>
                    <span>{t.agent_name || '未认领'}</span>
                    {t.waiting_seconds != null && (
                      <span className={t.waiting_overdue ? 'wait-overdue' : ''}>
                        {t.waiting_overdue ? '⏰ ' : ''}已等 {fmtWait(t.waiting_seconds)}
                      </span>
                    )}
                    {t.waiting_seconds == null && t.priority != null && t.priority !== '' && <span>优先级 {String(t.priority)}</span>}
                    {t.waiting_seconds == null && <span>{fmtTime(t.updated_at || t.created_at)}</span>}
                  </span>
                </button>
              ))}
              {shownChecks.map((c) => (
                <button key={`c${c.id}`} className="kcard kcard-check" onClick={() => onOpenCheck(c.id)}>
                  <span className="kcard-title">📌 {c.title}</span>
                  <span className="kcard-meta">
                    <span className="badge st-claimed">常态清单</span>
                    <span>{defaultName ? `默认：${defaultName}` : '未下发'}</span>
                    {c.last_task_id != null && (
                      <span>最近 #{c.last_task_id} {TASK_BADGE[c.last_task_status || ''] || c.last_task_status}</span>)}
                    {c.channel_id == null && <span>未归属</span>}
                    <span>{fmtTime(c.created_at)}</span>
                  </span>
                </button>
              ))}
              {total === 0 && <div className="kanban-empty">空</div>}
              {(hidden > 0 || open) && total > LIMIT && (
                <button className="kanban-more" onClick={() => setExpanded((s) => ({ ...s, [col.key]: !open }))}>
                  {open ? '收起' : `展开更多（还有 ${hidden} 张）`}
                </button>
              )}
              {col.key === 'todo' && (
                <div className="check-add">
                  <input value={draft} placeholder="加一条待办…" onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') void add(); }} />
                  <button className="btn btn-sm" onClick={() => void add()}>加</button>
                </div>
              )}
            </div>
          </div>
        );
      })}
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
    const decision = line.match(/^(决策（[^）]+）)[：:]\s*(.*)$/);
    let title = '';
    let rest = '';
    if (decision) { title = decision[1]; rest = decision[2]; }
    else if (bracket) { title = bracket[1]; rest = bracket[2]; }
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

function ChecklistDetail({ item, channels, agents, siblings, dispatchTo, setDispatchTo, onSelect, onClose, onDecide, onChanged, notify }: {
  item: ChecklistItem; channels: Channel[]; agents: Agent[]; siblings: ChecklistItem[];
  dispatchTo: number; setDispatchTo: (v: number) => void;
  onSelect: (id: number) => void; onClose: () => void;
  onDecide: (i: ChecklistItem, agentId: number, decision: 'do' | 'skip', instruction: string) => Promise<{ record: string; taskId?: number } | undefined>;
  onChanged: () => void; notify: (m: string, e?: boolean) => void;
}) {
  const ch = channels.find((c) => c.id === item.channel_id) || null;
  const statusLabel = { todo: '待办', doing: '🔄 进行中', done: '✅ 已完成' }[item.status];
  const sections = item.note ? parseNote(item.note) : [];
  const nextStep = sections.find((s) => s.title === '下一步')?.body.trim() || '';
  const [instruction, setInstruction] = useState('');
  const [deciding, setDeciding] = useState<'do' | 'skip' | null>(null);
  const [decided, setDecided] = useState<{ record: string; taskId?: number } | null>(null);
  useEffect(() => {
    setInstruction(''); setDeciding(null);
    // 从记录里恢复已决策状态（含已下发任务号），防重复点
    const recs = (item.note || '').split('\n').filter((l) => /^决策（/.test(l.trim()));
    const last = recs[recs.length - 1]?.trim();
    if (last) {
      const m = last.match(/任务 #(\d+)/);
      setDecided({ record: last, taskId: m ? Number(m[1]) : undefined });
    } else setDecided(null);
  }, [item.id, item.note]);
  const decide = async (decision: 'do' | 'skip') => {
    if (deciding || (decided && !instruction.trim())) return;
    setDeciding(decision);
    try {
      const r = await onDecide(item, dispatchTo, decision, instruction);
      if (r) setDecided(r);
      setInstruction('');
    } catch (e) { notify(e instanceof Error ? e.message : '确认失败', true); }
    finally { setDeciding(null); }
  };
  const buttonsDisabled = !!deciding || (!!decided && !instruction.trim());
  return (
    <div className="board-body check-detail">
      <h2 className="check-detail-title">{item.title}</h2>
      <div className="check-detail-meta">
        <span className="tag-chip">{ch ? `${ch.icon || '💬'} ${ch.name}` : '未归属'}</span>
        <span className="tag-chip">{statusLabel}</span>
        {item.source && <span className="tag-chip">来源：{item.source}</span>}
        {decided?.taskId != null && <span className="tag-chip check-decided-chip">已下发任务 #{decided.taskId}</span>}
      </div>
      {item.status !== 'done' && (
        <div className="decision-box">
          <div className="check-detail-sec-title">🧭 在这里确认决策（唯一下发入口）</div>
          {decided && (
            <div className="check-decided">✅ 已决策：{decided.record}
              {decided.taskId != null ? '' : ''}<br />
              <span className="decision-hint">按钮已禁用防重复下发；要下新指令，先在下方输入自定义指令再确认。</span>
            </div>
          )}
          <textarea className="decision-input" rows={2} value={instruction} disabled={!!deciding}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder={nextStep
              ? `自定义指令（留空就按下一步：${nextStep}；点不做时可写原因）`
              : '自定义指令：具体要干的活（点不做时可写原因）'} />
          <div className="decision-btns">
            <button className="btn btn-primary" disabled={buttonsDisabled}
              onClick={() => void decide('do')}>
              {deciding === 'do' ? '下发中…' : decided && !instruction.trim() ? '✅ 已下发' : '✅ 就按下一步做'}
            </button>
            <button className="btn btn-danger" disabled={buttonsDisabled}
              onClick={() => void decide('skip')}>
              {deciding === 'skip' ? '处理中…' : '❌ 不做/跳过'}
            </button>
            <label className="check-detail-field">下发给
              <select value={dispatchTo} onChange={(e) => setDispatchTo(Number(e.target.value))}>
                <option value={-1}>跟随频道默认成员</option>
                <option value={0}>自动认领</option>
                {agents.filter((a) => a.enabled).map((a) => (
                  <option key={a.id} value={a.id}>{a.name}</option>
                ))}
              </select>
            </label>
          </div>
        </div>
      )}
      {sections.length > 0 ? (
        <div className="check-compact">
          {sections.map((sec, idx) => (
            <div key={idx} className="check-compact-row">
              <span className="check-compact-title">{sec.title}</span>
              <span className="check-compact-body">{sec.body}</span>
            </div>
          ))}
        </div>
      ) : <div className="board-empty">暂无上下文记录。在上方决策区输入指令确认下发。</div>}
      <div className="check-detail-smallrow">
        <label className="check-label">
          <input type="checkbox" checked={item.status === 'done'}
            onChange={async (e) => {
              await api.updateChecklist(item.id, { status: e.target.checked ? 'done' : 'todo' });
              notify(e.target.checked ? '已标记完成' : '已恢复待办'); onChanged();
            }} />
          标记完成
        </label>
        <label className="check-detail-field">归属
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
        <button className="btn btn-ghost btn-sm" onClick={onClose}>回任务看板</button>
      </div>
      {siblings.length > 1 && (
        <div className="check-detail-siblings">
          <div className="board-group-title">本频道清单（{siblings.length}）</div>
          <div className="check-sibling-row">
            {siblings.map((sib) => (
              <button key={sib.id}
                className={`check-sibling ${sib.id === item.id ? 'check-sibling-on' : ''} ${sib.status === 'done' ? 'check-done' : ''}`}
                onClick={() => onSelect(sib.id)}>
                {sib.status === 'doing' ? '🔄 ' : sib.status === 'done' ? '✅ ' : '📌 '}{sib.title}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/* ---------------- 幕僚长：给目标 ---------------- */

function PlanModal({ channel, agents, notify, onClose, onDone }: {
  channel: Channel; agents: Agent[];
  notify: (m: string, e?: boolean) => void; onClose: () => void; onDone: () => void;
}) {
  const enabled = agents.filter((a) => a.enabled);
  const defaultPlanner =
    (channel.default_agent_id && enabled.find((a) => a.id === channel.default_agent_id)?.id)
    || enabled.find((a) => a.adapter === 'openai_compatible')?.id
    || enabled.find((a) => a.adapter === 'container_agent')?.id
    || enabled[0]?.id || 0;
  const [goal, setGoal] = useState('');
  const [plannerId, setPlannerId] = useState<number>(defaultPlanner);
  const [items, setItems] = useState<PlanItem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  async function decompose() {
    if (!goal.trim()) return notify('先输入目标', true);
    setBusy(true); setErr('');
    try {
      const r = await api.plan({ goal: goal.trim(), channel_id: channel.id, agent_id: plannerId || undefined });
      setItems(r.items.length ? r.items : [{ title: goal.trim().slice(0, 80), body: goal.trim(), acceptance: '', agent_id: null }]);
      notify(`幕僚长（${r.planner.name}）拆出 ${r.items.length} 条子任务，确认后再派发`);
    } catch (e) {
      const msg = e instanceof Error ? e.message : '拆解失败';
      setErr(msg); notify(msg, true);
    } finally { setBusy(false); }
  }

  async function confirm() {
    const list = (items || []).filter((i) => i.title.trim());
    if (!list.length) return notify('没有可派发的子任务（标题不能为空）', true);
    setBusy(true); setErr('');
    try {
      const r = await api.planConfirm({ channel_id: channel.id, goal: goal.trim(), items: list });
      notify(`已派发 ${r.created} 条子任务到「${channel.name}」看板`);
      onDone();
    } catch (e) {
      const msg = e instanceof Error ? e.message : '派发失败';
      setErr(msg); notify(msg, true);
    } finally { setBusy(false); }
  }

  const patch = (idx: number, p: Partial<PlanItem>) =>
    setItems((v) => (v || []).map((it, i) => (i === idx ? { ...it, ...p } : it)));

  return (
    <Modal title="🎯 给目标 · 幕僚长拆解" onClose={onClose} wide>
      <p className="modal-hint">输入目标，幕僚长拆成子任务；可改标题/正文/验收标准、选负责人、删行加行，确认后批量建卡派发到「{channel.name}」。</p>
      <div className="opc-form">
        <label>目标
          <textarea rows={3} value={goal} autoFocus onChange={(e) => setGoal(e.target.value)}
            placeholder="如：把工作台做成一人公司操作系统，先上幕僚长和公司记忆" />
        </label>
        <div className="form-row">
          <label>拆解成员（幕僚长）
            <select value={plannerId} onChange={(e) => setPlannerId(Number(e.target.value))}>
              {enabled.length === 0 && <option value={0}>（无启用成员）</option>}
              {enabled.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}{a.adapter === 'openai_compatible' ? '（对话）' : `（${a.adapter}，无直连）`}
                </option>
              ))}
            </select>
          </label>
          <button className="btn btn-primary opc-decompose" disabled={busy || !goal.trim()} onClick={() => void decompose()}>
            {busy && !items ? '拆解中…' : items ? '重新拆解' : '🧭 拆解'}
          </button>
        </div>
        {err && <div className="opc-err">{err}</div>}
        {items && (
          <>
            <div className="opc-items">
              {items.map((it, idx) => (
                <div key={idx} className="opc-item">
                  <div className="opc-item-head">
                    <span className="opc-item-no">{idx + 1}</span>
                    <input value={it.title} placeholder="子任务标题"
                      onChange={(e) => patch(idx, { title: e.target.value })} />
                    <select value={it.agent_id ?? 0}
                      onChange={(e) => patch(idx, { agent_id: Number(e.target.value) || null })}>
                      <option value={0}>自动认领{it.assignee_hint ? `（建议：${it.assignee_hint}）` : ''}</option>
                      {enabled.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                    </select>
                    <button className="btn btn-sm btn-ghost-danger" title="删这一行"
                      onClick={() => setItems((v) => (v || []).filter((_, i) => i !== idx))}>✕</button>
                  </div>
                  <textarea rows={2} value={it.body || ''} placeholder="正文：具体要做什么、背景与范围"
                    onChange={(e) => patch(idx, { body: e.target.value })} />
                  <input value={it.acceptance || ''} placeholder="验收标准：可核查的完成条件"
                    onChange={(e) => patch(idx, { acceptance: e.target.value })} />
                </div>
              ))}
            </div>
            <button className="btn btn-ghost btn-sm" style={{ alignSelf: 'flex-start' }}
              onClick={() => setItems((v) => [...(v || []), { title: '', body: '', acceptance: '', agent_id: null }])}>
              ＋ 加一行
            </button>
          </>
        )}
      </div>
      <div className="form-actions">
        <button className="btn" onClick={onClose}>取消</button>
        {items && (
          <button className="btn btn-primary" disabled={busy} onClick={() => void confirm()}>
            {busy ? '派发中…' : `确认派发 ${items.filter((i) => i.title.trim()).length} 条`}
          </button>
        )}
      </div>
    </Modal>
  );
}

/* ---------------- 公司记忆 ---------------- */

function MemoryModal({ channel, channels, notify, onClose }: {
  channel: Channel | null; channels: Channel[];
  notify: (m: string, e?: boolean) => void; onClose: () => void;
}) {
  const [scope, setScope] = useState<'channel' | 'all'>(channel ? 'channel' : 'all');
  const [q, setQ] = useState('');
  const [list, setList] = useState<MemoryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [toChannel, setToChannel] = useState(!!channel);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setList(await api.memories({
        channel_id: scope === 'channel' && channel ? channel.id : undefined,
        q: q.trim() || undefined,
      }));
    } catch (e) { notify(e instanceof Error ? e.message : '加载记忆失败', true); }
    finally { setLoading(false); }
  }, [scope, channel, q, notify]);

  useEffect(() => { void load(); }, [load]);

  async function add() {
    if (!title.trim()) return notify('先填记忆标题', true);
    try {
      await api.createMemory({
        title: title.trim(), content: content.trim(),
        channel_id: toChannel && channel ? channel.id : null,
      });
      setTitle(''); setContent('');
      notify('已存入公司记忆');
      void load();
    } catch (e) { notify(e instanceof Error ? e.message : '保存失败', true); }
  }

  const channelName = (id?: number | null) =>
    id == null ? '全局' : channels.find((c) => c.id === id)?.name || `频道${id}`;

  return (
    <Modal title="🧠 公司记忆" onClose={onClose} wide>
      <p className="modal-hint">任务完成/待验收时自动沉淀结果摘要；派单时按频道自动带最近 5 条。也可手动添加经验与规矩。</p>
      <div className="opc-form">
        <div className="form-row">
          <label>范围
            <select value={scope} onChange={(e) => setScope(e.target.value as 'channel' | 'all')}>
              {channel && <option value="channel">本频道（{channel.name}）</option>}
              <option value="all">全部</option>
            </select>
          </label>
          <label>搜索
            <input value={q} placeholder="搜标题或内容，回车搜索" onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void load(); }} />
          </label>
          <button className="btn opc-decompose" onClick={() => void load()}>搜索</button>
        </div>
        <div className="opc-items opc-memories">
          {loading && <div className="empty-hint">加载中…</div>}
          {!loading && list.length === 0 && <div className="empty-hint">暂无记忆。任务完成后会自动沉淀，或在下方手动添加。</div>}
          {list.map((m) => (
            <div key={m.id} className="opc-item">
              <div className="opc-item-head">
                <span className="opc-memory-title">{m.title}</span>
                <span className="tag-chip">{channelName(m.channel_id)}</span>
                {m.source_task_id != null && <span className="tag-chip">任务 #{m.source_task_id}</span>}
                <span className="opc-memory-time">{fmtTime(m.created_at)}</span>
                <button className="btn btn-sm btn-ghost-danger" title="删除这条记忆"
                  onClick={async () => {
                    if (!window.confirm(`删除记忆「${m.title}」？`)) return;
                    try { await api.deleteMemory(m.id); notify('已删除'); void load(); }
                    catch (e) { notify(e instanceof Error ? e.message : '删除失败', true); }
                  }}>✕</button>
              </div>
              {m.content && <div className="opc-memory-body">{m.content}</div>}
            </div>
          ))}
        </div>
        <div className="opc-add-memory">
          <div className="check-detail-sec-title">手动添加</div>
          <input value={title} placeholder="标题，如：交付规矩" onChange={(e) => setTitle(e.target.value)} />
          <textarea rows={2} value={content} placeholder="内容：经验、规矩、结论…"
            onChange={(e) => setContent(e.target.value)} />
          <div className="form-row opc-add-row">
            {channel && (
              <label className="check-label">
                <input type="checkbox" checked={toChannel} onChange={(e) => setToChannel(e.target.checked)} />
                存到本频道（{channel.name}），不勾为全局
              </label>
            )}
            <button className="btn btn-primary" onClick={() => void add()}>＋ 存入记忆</button>
          </div>
        </div>
      </div>
      <div className="form-actions">
        <button className="btn" onClick={onClose}>关闭</button>
      </div>
    </Modal>
  );
}

/* ---------------- 绩效 / 额度 ---------------- */

function PerfModal({ notify, onClose }: {
  notify: (m: string, e?: boolean) => void; onClose: () => void;
}) {
  const [rows, setRows] = useState<AgentStat[]>([]);
  const [quotaRaw, setQuotaRaw] = useState<string>('');
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    (async () => {
      try {
        const r = await api.agentStats();
        setRows(r.agents);
        if (r.quota_raw?.workers && Object.keys(r.quota_raw.workers).length) {
          setQuotaRaw(Object.entries(r.quota_raw.workers)
            .map(([k, v]) => `${k}：${quotaText(v as AgentStat['quota'])}`).join('\n'));
        }
      } catch (e) { notify(e instanceof Error ? e.message : '加载绩效失败', true); }
      finally { setLoading(false); }
    })();
  }, [notify]);
  return (
    <Modal title="📊 绩效 / 额度" onClose={onClose} wide>
      <p className="modal-hint">今日/本周完成按完成时间算（本周一至今）；成功率 = 完成 ÷（完成+失败+阻塞）；额度来自服务器 worker-quota.json，按成员名/工人名匹配。</p>
      {loading ? <div className="empty-hint">加载中…</div> : (
        <div className="opc-table-wrap">
          <table className="opc-table">
            <thead><tr><th>成员</th><th>今日完成</th><th>本周完成</th><th>成功率</th><th>在手</th><th>额度</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.agent_id} className={r.enabled ? '' : 'opc-row-off'}>
                  <td>{r.name}{r.enabled ? '' : '（停用）'}</td>
                  <td>{r.today_done}</td>
                  <td>{r.week_done}</td>
                  <td>{r.success_rate == null ? '—' : `${Math.round(r.success_rate * 100)}%`}</td>
                  <td>{r.in_hand}</td>
                  <td>{quotaText(r.quota)}</td>
                </tr>
              ))}
              {rows.length === 0 && <tr><td colSpan={6}>暂无成员</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {quotaRaw && (
        <div className="opc-quota-raw">
          <div className="check-detail-sec-title">未匹配到成员的额度（原样摘要）</div>
          <pre>{quotaRaw}</pre>
        </div>
      )}
      <div className="form-actions"><button className="btn" onClick={onClose}>关闭</button></div>
    </Modal>
  );
}


/* ---------------- 视频额度状态 ---------------- */

function VideoQuotaModal({ notify, onClose }: {
  notify: (m: string, e?: boolean) => void; onClose: () => void;
}) {
  const [data, setData] = useState<VideoQuota | null>(null);
  const [loading, setLoading] = useState(true);
  const [url, setUrl] = useState('');
  const [key, setKey] = useState('');
  const load = useCallback(async () => {
    try { setData(await api.videoQuota()); }
    catch (e) { notify(e instanceof Error ? e.message : '加载视频额度失败', true); }
    finally { setLoading(false); }
  }, [notify]);
  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 60000);
    return () => window.clearInterval(t);
  }, [load]);
  const save = async () => {
    try {
      await api.saveVideoQuota({ quota_url: url.trim(), admin_key: key.trim() || undefined });
      setKey(''); notify('视频额度配置已保存'); setLoading(true); void load();
    } catch (e) { notify(e instanceof Error ? e.message : '保存失败', true); }
  };
  return (
    <Modal title="🎬 视频额度" onClose={onClose} wide>
      <p className="modal-hint">视频剩余条数上游不提供，此为冷却与用量状态，不代表还能生成几条。近7天成功数按账号池记录推算，工人窗口直生不计入，预计恢复为推算参考。面板打开时每分钟自动刷新。</p>
      {data?.quota_exhausted && (
        <div className="vquota-alert">🔴 近 7 天有任务明确回额度上限（任务 #{data.quota_exhausted.task_id}
          {data.quota_exhausted.at ? ` · ${fmtTime(data.quota_exhausted.at)}` : ''}）：{data.quota_exhausted.text}</div>
      )}
      {loading && !data ? <div className="empty-hint">加载中…</div> : !data?.configured ? (
        <div>
          <p className="modal-hint">尚未配置。在下方填账号池服务的 quota_url（服务根地址或完整 /admin/accounts）和 admin key；或在视频成员配置里填 quota_url / quota_admin_key。key 只存服务器、不回显。</p>
          <div className="vquota-form">
            <input placeholder="quota_url，如 http://服务器:端口" value={url} onChange={(e) => setUrl(e.target.value)} />
            <input type="password" placeholder="admin key" value={key} onChange={(e) => setKey(e.target.value)} />
            <button className="btn btn-primary" onClick={() => void save()}>保存并拉取</button>
          </div>
        </div>
      ) : (
        <div>
          <p className="modal-hint">可用号 {data.available}/{data.total}（未冷却）· 来源 {data.source || '-'}
            {data.fetched_at ? ` · ${fmtTime(data.fetched_at)}` : ''}</p>
          {data.error && <div className="vquota-alert">{data.error}</div>}
          <div className="opc-table-wrap">
            <table className="opc-table">
              <thead><tr><th>账号</th><th>状态</th><th>冷却恢复</th><th>24h生成</th><th>近7天成功</th><th>预计恢复</th><th>周用量</th><th>重置</th></tr></thead>
              <tbody>
                {data.accounts.map((a, i) => (
                  <tr key={String(a.id ?? i)} className={a.cooling ? 'opc-row-off' : ''}>
                    <td>{a.label}</td>
                    <td>{a.cooling ? `🧊 冷却中${a.cooldown_reason ? `（${a.cooldown_reason}）` : ''}` : '✅ 可用'}{a.health ? ` · ${a.health}` : ''}</td>
                    <td>{a.cooling && a.cooldown_until ? fmtTime(a.cooldown_until) : '—'}</td>
                    <td>{a.video_24h_count ?? '—'}</td>
                    <td>{a.video_7d_count ?? 0}</td>
                    <td>{a.video_est_recovery ? fmtTime(a.video_est_recovery) : '—'}</td>
                    <td>{a.weekly_pct == null ? '—' : `${a.weekly_pct}%`}</td>
                    <td>{a.weekly_reset ?? '—'}</td>
                  </tr>
                ))}
                {data.accounts.length === 0 && <tr><td colSpan={8}>暂无账号数据</td></tr>}
              </tbody>
            </table>
          </div>
          <details className="vquota-cfg">
            <summary>改配置</summary>
            <div className="vquota-form">
              <input placeholder="quota_url（留空清除，改走成员配置）" value={url} onChange={(e) => setUrl(e.target.value)} />
              <input type="password" placeholder={data.has_admin_key ? 'admin key（已存，留空不改）' : 'admin key'} value={key} onChange={(e) => setKey(e.target.value)} />
              <button className="btn" onClick={() => void save()}>保存</button>
            </div>
          </details>
        </div>
      )}
      <div className="form-actions">
        <button className="btn" onClick={() => void load()}>刷新</button>
        <button className="btn" onClick={onClose}>关闭</button>
      </div>
    </Modal>
  );
}

/* ---------------- 定时 / 周期任务 ---------------- */

const WEEKDAY_LABEL = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function scheduleWhen(s: Schedule): string {
  if (s.cron_kind === 'once') return `一次 · ${s.run_at ? fmtTime(s.run_at) : ''}`;
  if (s.cron_kind === 'daily') return `每天 ${s.time_of_day || ''}`;
  return `每${WEEKDAY_LABEL[s.weekday ?? 0] || ''} ${s.time_of_day || ''}`;
}

function ScheduleModal({ channels, agents, channelId, notify, onClose, onChanged }: {
  channels: Channel[]; agents: Agent[]; channelId: number | null;
  notify: (m: string, e?: boolean) => void; onClose: () => void; onChanged: () => void;
}) {
  const [list, setList] = useState<Schedule[]>([]);
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [cid, setCid] = useState<number>(channelId ?? channels[0]?.id ?? 0);
  const [agentId, setAgentId] = useState(0);
  const [kind, setKind] = useState<'once' | 'daily' | 'weekly'>('daily');
  const [runAt, setRunAt] = useState('');
  const [timeOfDay, setTimeOfDay] = useState('09:00');
  const [weekday, setWeekday] = useState(0);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { setList(await api.schedules()); }
    catch (e) { notify(e instanceof Error ? e.message : '加载定时任务失败', true); }
  }, [notify]);
  useEffect(() => { void load(); }, [load]);

  async function create() {
    if (!title.trim()) return notify('先填标题', true);
    if (!cid) return notify('先选频道', true);
    if (kind === 'once' && !runAt) return notify('选触发时间', true);
    setBusy(true);
    try {
      await api.createSchedule({
        title: title.trim(), body: body.trim(), channel_id: cid,
        agent_id: agentId || null, cron_kind: kind,
        run_at: kind === 'once' ? runAt : null,
        time_of_day: kind === 'once' ? null : timeOfDay,
        weekday: kind === 'weekly' ? weekday : null,
      });
      setTitle(''); setBody('');
      notify('定时任务已建，到点自动建卡派发');
      void load(); onChanged();
    } catch (e) { notify(e instanceof Error ? e.message : '创建失败', true); }
    finally { setBusy(false); }
  }

  return (
    <Modal title="⏰ 定时任务" onClose={onClose} wide>
      <p className="modal-hint">到点自动在所选频道建卡派发：选了成员就指定派发，不选自动认领。错过的时间只补跑一次。</p>
      <div className="opc-form">
        <div className="opc-items">
          {list.length === 0 && <div className="empty-hint">暂无定时任务，在下方新建。</div>}
          {list.map((s) => (
            <div key={s.id} className={`opc-item ${s.enabled ? '' : 'opc-row-off'}`}>
              <div className="opc-item-head">
                <span className="opc-memory-title">{s.title}</span>
                <span className="tag-chip">{scheduleWhen(s)}</span>
                <span className="tag-chip">{s.channel_name || `频道${s.channel_id}`}</span>
                <span className="tag-chip">{s.agent_name || '自动认领'}</span>
                <button className="btn btn-sm" onClick={async () => {
                  try {
                    await api.updateSchedule(s.id, { enabled: !s.enabled });
                    notify(s.enabled ? '已停用' : '已启用'); void load();
                  } catch (e) { notify(e instanceof Error ? e.message : '操作失败', true); }
                }}>{s.enabled ? '停用' : '启用'}</button>
                <button className="btn btn-sm btn-ghost-danger" onClick={async () => {
                  if (!window.confirm(`删除定时任务「${s.title}」？`)) return;
                  try { await api.deleteSchedule(s.id); notify('已删除'); void load(); }
                  catch (e) { notify(e instanceof Error ? e.message : '删除失败', true); }
                }}>删除</button>
              </div>
              <div className="opc-memory-body">
                {s.body ? `${s.body}\n` : ''}
                {s.next_run_at ? `下次：${fmtTime(s.next_run_at)}` : '无下次（已停用/已触发）'}
                {s.last_run_at ? ` · 上次：${fmtTime(s.last_run_at)}` : ''}
              </div>
            </div>
          ))}
        </div>
        <div className="opc-add-memory">
          <div className="check-detail-sec-title">新建定时任务</div>
          <input value={title} placeholder="标题，如：每日巡检" onChange={(e) => setTitle(e.target.value)} />
          <textarea rows={2} value={body} placeholder="正文：到点派发的任务内容"
            onChange={(e) => setBody(e.target.value)} />
          <div className="form-row">
            <label>频道
              <select value={cid} onChange={(e) => setCid(Number(e.target.value))}>
                {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </label>
            <label>成员
              <select value={agentId} onChange={(e) => setAgentId(Number(e.target.value))}>
                <option value={0}>自动认领</option>
                {agents.filter((a) => a.enabled).map((a) => (
                  <option key={a.id} value={a.id}>{a.name}</option>
                ))}
              </select>
            </label>
            <label>类型
              <select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
                <option value="once">一次</option>
                <option value="daily">每天</option>
                <option value="weekly">每周</option>
              </select>
            </label>
            {kind === 'once' && (
              <label>触发时间
                <input type="datetime-local" value={runAt} onChange={(e) => setRunAt(e.target.value)} />
              </label>
            )}
            {kind === 'weekly' && (
              <label>星期
                <select value={weekday} onChange={(e) => setWeekday(Number(e.target.value))}>
                  {WEEKDAY_LABEL.map((w, i) => <option key={w} value={i}>{w}</option>)}
                </select>
              </label>
            )}
            {kind !== 'once' && (
              <label>时间
                <input type="time" value={timeOfDay} onChange={(e) => setTimeOfDay(e.target.value)} />
              </label>
            )}
          </div>
          <div className="form-row opc-add-row">
            <span />
            <button className="btn btn-primary" disabled={busy} onClick={() => void create()}>
              {busy ? '创建中…' : '＋ 新建'}
            </button>
          </div>
        </div>
      </div>
      <div className="form-actions"><button className="btn" onClick={onClose}>关闭</button></div>
    </Modal>
  );
}

/* ---------------- 例外收件箱 ---------------- */

const EXC_KIND_LABEL: Record<string, string> = {
  redline: '🚨 红线动作', blocked: '🧱 真阻塞',
  quota: '⛽ 额度取舍', verify_failed: '🔁 验收反复失败',
};

function excOptions(e: DurableException): string[] {
  if (Array.isArray(e.options)) return e.options.map(String);
  if (typeof e.options === 'string' && e.options) {
    try {
      const v = JSON.parse(e.options) as unknown;
      return Array.isArray(v) ? v.map(String) : [];
    } catch { return []; }
  }
  return [];
}

const fmtEpoch = (sec?: number | null) =>
  sec ? fmtTime(new Date(sec * 1000).toISOString()) : '';

function ExceptionInboxModal({ notify, onClose, onChanged }: {
  notify: (m: string, e?: boolean) => void; onClose: () => void; onChanged: () => void;
}) {
  const [items, setItems] = useState<DurableException[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState<number | 'batch' | null>(null);

  const load = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const list = await api.durableExceptions();
      setItems(list);
      setSelected((prev) => new Set([...prev].filter((id) => list.some((x) => x.id === id))));
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载例外收件箱失败');
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function decide(ids: number[], decision: 'approved' | 'rejected') {
    if (!ids.length || busy != null) return;
    setBusy(ids.length === 1 ? ids[0] : 'batch');
    const results = await Promise.allSettled(ids.map((id) => api.decideException(id, decision)));
    const okIds = ids.filter((_, i) => results[i].status === 'fulfilled');
    const failCount = ids.length - okIds.length;
    setBusy(null);
    if (okIds.length) {
      setItems((prev) => prev.filter((x) => !okIds.includes(x.id)));
      setSelected((prev) => new Set([...prev].filter((id) => !okIds.includes(id))));
      notify(decision === 'approved'
        ? `已批准 ${okIds.length} 条，任务原地续跑`
        : `已拒绝 ${okIds.length} 条，任务停在 blocked`);
      onChanged();
    }
    if (failCount) {
      const first = results.find((r) => r.status === 'rejected') as PromiseRejectedResult;
      notify(`${failCount} 条拍板失败：${first.reason instanceof Error ? first.reason.message : '未知错误'}`, true);
      void load();
    }
  }

  const toggle = (id: number) => setSelected((prev) => {
    const n = new Set(prev);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });
  const allSelected = items.length > 0 && selected.size === items.length;

  return (
    <Modal title={`📥 例外收件箱${items.length ? `（${items.length} 条待拍板）` : ''}`} onClose={onClose} wide>
      <p className="modal-hint">只有红线动作、真阻塞、额度取舍、验收反复失败会进这里。批准 = 任务原地续跑；拒绝 = 停在 blocked 不执行；超时未拍 = 不动。</p>
      {loading && <div className="empty-hint">加载中…</div>}
      {!loading && error && (
        <div className="exc-error">
          <span>⚠️ {error}</span>
          <button className="btn btn-sm" onClick={() => void load()}>重试</button>
        </div>
      )}
      {!loading && !error && items.length === 0 && (
        <div className="empty-hint">🎉 没有待拍板的例外，任务都在自己跑。</div>
      )}
      {!loading && !error && items.length > 0 && (
        <>
          <div className="exc-batch-bar">
            <label className="exc-check">
              <input type="checkbox" checked={allSelected}
                onChange={() => setSelected(allSelected ? new Set() : new Set(items.map((x) => x.id)))} />
              全选
            </label>
            <span className="exc-batch-count">已选 {selected.size} 条</span>
            <span className="exc-batch-spacer" />
            <button className="btn btn-sm btn-primary" disabled={!selected.size || busy != null}
              onClick={() => void decide([...selected], 'approved')}>
              {busy === 'batch' ? '拍板中…' : `✅ 批量批准${selected.size ? `（${selected.size}）` : ''}`}
            </button>
            <button className="btn btn-sm btn-danger" disabled={!selected.size || busy != null}
              onClick={() => void decide([...selected], 'rejected')}>
              {`🚫 批量拒绝${selected.size ? `（${selected.size}）` : ''}`}
            </button>
          </div>
          <div className="exc-list">
            {items.map((e) => (
              <div key={e.id} className="exc-row">
                <label className="exc-check">
                  <input type="checkbox" checked={selected.has(e.id)} onChange={() => toggle(e.id)} />
                </label>
                <div className="exc-main">
                  <div className="exc-title">
                    <span className={`tag-chip exc-kind-${e.kind}`}>{EXC_KIND_LABEL[e.kind] || e.kind}</span>
                    <span>{e.task_title || `任务 #${e.task_id}`}</span>
                    <span className="exc-meta">#{e.task_id}</span>
                  </div>
                  <div className="exc-summary">{e.summary || '（无说明）'}</div>
                  <div className="exc-meta">
                    {fmtEpoch(e.created_at) && <>抛出于 {fmtEpoch(e.created_at)}</>}
                    {fmtEpoch(e.expires_at) && <> · 截止 {fmtEpoch(e.expires_at)}（超时不动）</>}
                    {excOptions(e).length > 0 && <> · 选项：{excOptions(e).join(' / ')}</>}
                  </div>
                </div>
                <div className="exc-actions">
                  <button className="btn btn-sm btn-primary" disabled={busy != null}
                    onClick={() => void decide([e.id], 'approved')}>
                    {busy === e.id ? '…' : '✅ 批准'}
                  </button>
                  <button className="btn btn-sm btn-danger" disabled={busy != null}
                    onClick={() => void decide([e.id], 'rejected')}>🚫 拒绝</button>
                </div>
              </div>
            ))}
          </div>
        </>
      )}
      <div className="form-actions">
        <button className="btn" onClick={() => void load()} disabled={loading}>🔄 刷新</button>
        <button className="btn" onClick={onClose}>关闭</button>
      </div>
    </Modal>
  );
}

/* ---------------- 每日战报 ---------------- */

function ReportModal({ notify, onClose }: {
  notify: (m: string, e?: boolean) => void; onClose: () => void;
}) {
  const [report, setReport] = useState<DailyReport | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    (async () => {
      try { setReport(await api.dailyReport()); }
      catch (e) { notify(e instanceof Error ? e.message : '加载战报失败', true); }
      finally { setLoading(false); }
    })();
  }, [notify]);

  async function copy() {
    if (!report) return;
    try {
      await navigator.clipboard.writeText(report.text);
      notify('战报已复制');
    } catch {
      const ta = document.createElement('textarea');
      ta.value = report.text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      notify('战报已复制');
    }
  }

  const sec = (title: string, items: string[]) => (
    <div className="check-detail-sec">
      <div className="check-detail-sec-title">{title}</div>
      <div className="check-detail-sec-body">
        {items.length ? items.map((x, i) => <div key={i}>- {x}</div>) : <div>- 无</div>}
      </div>
    </div>
  );

  return (
    <Modal title="📰 每日战报" onClose={onClose} wide>
      {loading && <div className="empty-hint">加载中…</div>}
      {!loading && report && (
        <div className="opc-form">
          <p className="modal-hint">{report.date} 战报：昨日（{report.yesterday.date}）完成 {report.yesterday.count} 条。</p>
          {sec(`昨日完成 ${report.yesterday.count}`,
            report.yesterday.tasks.map((t) => `#${t.id} ${t.title}${t.agent_name ? `（${t.agent_name}）` : ''}`))}
          {sec(`阻塞 ${report.blocked.length}`,
            report.blocked.map((t) => `#${t.id} ${t.title}${t.error ? `：${t.error}` : ''}`))}
          {sec(`今日待办 ${report.today_todo.count}`, [
            ...report.today_todo.checklist.map((c) => `📌 ${c.title}`),
            ...report.today_todo.queued.map((t) => `🕐 #${t.id} ${t.title}`),
          ])}
          {sec(`待审批 ${report.pending_approval.length}`,
            report.pending_approval.map((t) => `#${t.id} ${t.title}`))}
        </div>
      )}
      <div className="form-actions">
        <button className="btn" onClick={onClose}>关闭</button>
        <button className="btn btn-primary" disabled={!report} onClick={() => void copy()}>
          📋 一键复制文本
        </button>
      </div>
    </Modal>
  );
}

/* ---------------- 经营看板 ---------------- */

const money = (v: number) => `${v < 0 ? '-' : ''}¥${Math.abs(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`;

function BusinessModal({ channels, channelId, notify, onClose }: {
  channels: Channel[]; channelId: number | null;
  notify: (m: string, e?: boolean) => void; onClose: () => void;
}) {
  const today = new Date();
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
  const [summary, setSummary] = useState<BusinessSummary | null>(null);
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [cid, setCid] = useState<number>(channelId ?? 0);
  const [kind, setKind] = useState<'income' | 'cost'>('income');
  const [amount, setAmount] = useState('');
  const [note, setNote] = useState('');
  const [entryDate, setEntryDate] = useState(todayStr);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [sum, list] = await Promise.all([api.businessSummary(), api.ledger()]);
      setSummary(sum);
      setEntries(list.filter((e) => e.entry_date.startsWith(sum.month)));
    } catch (e) { notify(e instanceof Error ? e.message : '加载经营看板失败', true); }
    finally { setLoading(false); }
  }, [notify]);
  useEffect(() => { void load(); }, [load]);

  async function add() {
    const amt = Number(amount);
    if (!amt || amt <= 0) return notify('金额要大于 0', true);
    setBusy(true);
    try {
      await api.createLedger({
        channel_id: cid || null, kind, amount: amt,
        note: note.trim(), entry_date: entryDate || todayStr,
      });
      setAmount(''); setNote('');
      notify(kind === 'income' ? '已记一笔收入' : '已记一笔成本');
      void load();
    } catch (e) { notify(e instanceof Error ? e.message : '记账失败', true); }
    finally { setBusy(false); }
  }

  return (
    <Modal title="💼 经营看板" onClose={onClose} wide>
      {loading && <div className="empty-hint">加载中…</div>}
      {!loading && summary && (
        <div className="opc-form">
          <div className="biz-summary-bar">
            <span>{summary.month} 本月</span>
            <span className="biz-income">收入 {money(summary.income)}</span>
            <span className="biz-cost">成本 {money(summary.cost)}</span>
            <span className={summary.net >= 0 ? 'biz-income' : 'biz-cost'}>
              净额 {money(summary.net)}</span>
          </div>
          <div className="biz-cards">
            {summary.channels.map((c) => (
              <div key={c.channel_id} className="biz-card">
                <div className="biz-card-head">{c.icon || '💬'} {c.name}</div>
                <div className="biz-card-tasks">
                  <span>待办 {c.tasks.todo}</span>
                  <span>进行中 {c.tasks.doing}</span>
                  <span>已完成 {c.tasks.done}</span>
                  <span className={c.tasks.blocked ? 'biz-cost' : ''}>阻塞 {c.tasks.blocked}</span>
                </div>
                <div className="biz-card-money">
                  <span className="biz-income">收 {money(c.income)}</span>
                  <span className="biz-cost">支 {money(c.cost)}</span>
                  <span className={c.net >= 0 ? 'biz-income' : 'biz-cost'}>净 {money(c.net)}</span>
                </div>
              </div>
            ))}
            {(summary.unassigned.income > 0 || summary.unassigned.cost > 0) && (
              <div className="biz-card">
                <div className="biz-card-head">🧾 未归属频道</div>
                <div className="biz-card-money">
                  <span className="biz-income">收 {money(summary.unassigned.income)}</span>
                  <span className="biz-cost">支 {money(summary.unassigned.cost)}</span>
                  <span className={summary.unassigned.net >= 0 ? 'biz-income' : 'biz-cost'}>
                    净 {money(summary.unassigned.net)}</span>
                </div>
              </div>
            )}
          </div>
          <div className="opc-add-memory">
            <div className="check-detail-sec-title">记一笔</div>
            <div className="form-row">
              <label>频道（业务线）
                <select value={cid} onChange={(e) => setCid(Number(e.target.value))}>
                  <option value={0}>未归属</option>
                  {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </label>
              <label>类型
                <select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
                  <option value="income">收入</option>
                  <option value="cost">成本</option>
                </select>
              </label>
              <label>金额（元）
                <input type="number" min="0" step="0.01" value={amount}
                  placeholder="如 1200" onChange={(e) => setAmount(e.target.value)} />
              </label>
              <label>日期
                <input type="date" value={entryDate}
                  onChange={(e) => setEntryDate(e.target.value)} />
              </label>
            </div>
            <input value={note} placeholder="备注，如：小区佣金 / 服务器月费"
              onChange={(e) => setNote(e.target.value)} />
            <div className="form-row opc-add-row">
              <span />
              <button className="btn btn-primary" disabled={busy} onClick={() => void add()}>
                {busy ? '记账中…' : '＋ 记一笔'}
              </button>
            </div>
          </div>
          <div className="opc-items">
            <div className="check-detail-sec-title">本月条目（{entries.length}）</div>
            {entries.length === 0 && <div className="empty-hint">本月还没记账，在上方记第一笔。</div>}
            {entries.map((e) => (
              <div key={e.id} className="opc-item">
                <div className="opc-item-head">
                  <span className={e.kind === 'income' ? 'biz-income' : 'biz-cost'}>
                    {e.kind === 'income' ? '＋' : '－'}{money(e.amount)}</span>
                  <span className="tag-chip">{e.channel_name || '未归属'}</span>
                  <span className="opc-memory-title">{e.note || '（无备注）'}</span>
                  <span className="opc-memory-time">{e.entry_date}</span>
                  <button className="btn btn-sm btn-ghost-danger" onClick={async () => {
                    if (!window.confirm(`删除这笔${e.kind === 'income' ? '收入' : '成本'} ${money(e.amount)}？`)) return;
                    try { await api.deleteLedger(e.id); notify('已删除'); void load(); }
                    catch (err) { notify(err instanceof Error ? err.message : '删除失败', true); }
                  }}>删除</button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      <div className="form-actions"><button className="btn" onClick={onClose}>关闭</button></div>
    </Modal>
  );
}

/* ---------------- 对外通知设置 ---------------- */

const NOTIFY_EVENT_LABELS: { key: keyof NotifySettings['events']; label: string }[] = [
  { key: 'done', label: '✅ 任务完成' },
  { key: 'blocked', label: '⚠ 任务阻塞' },
  { key: 'pending_approval', label: '⏳ 待审批' },
];

function NotifyModal({ notify, onClose }: {
  notify: (m: string, e?: boolean) => void; onClose: () => void;
}) {
  const [cfg, setCfg] = useState<NotifySettings | null>(null);
  const [url, setUrl] = useState('');
  const [format, setFormat] = useState<NotifyFormat>('generic');
  const [events, setEvents] = useState<NotifySettings['events']>(
    { done: true, blocked: true, pending_approval: true });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const c = await api.notifySettings();
        setCfg(c); setFormat(c.format); setEvents(c.events);
      } catch (e) { notify(e instanceof Error ? e.message : '加载通知设置失败', true); }
    })();
  }, [notify]);

  async function save() {
    setBusy(true);
    try {
      // 地址框留空 = 保留已配置地址（只改格式/事件）；填了才覆盖
      const c = await api.saveNotifySettings({
        ...(url.trim() ? { webhook_url: url.trim() } : {}),
        format, events,
      });
      setCfg(c); setUrl('');
      notify(c.configured ? '通知设置已保存' : '已保存（尚未配置 webhook 地址）');
    } catch (e) { notify(e instanceof Error ? e.message : '保存失败', true); }
    finally { setBusy(false); }
  }

  async function clearUrl() {
    if (!window.confirm('清除已配置的 webhook 地址？之后不再对外推送。')) return;
    setBusy(true);
    try {
      const c = await api.saveNotifySettings({ webhook_url: '', format, events });
      setCfg(c); setUrl('');
      notify('已清除 webhook 地址');
    } catch (e) { notify(e instanceof Error ? e.message : '清除失败', true); }
    finally { setBusy(false); }
  }

  async function sendTest() {
    setBusy(true);
    try {
      const r = await api.testNotify();
      notify(`测试消息已发出（HTTP ${r.status}），去群里看收到没有`);
    } catch (e) { notify(e instanceof Error ? e.message : '测试发送失败', true); }
    finally { setBusy(false); }
  }

  return (
    <Modal title="🔔 通知设置" onClose={onClose}>
      <div className="opc-form">
        <p className="modal-hint">
          任务状态变化时推送到飞书 / 企业微信群机器人，或任意 generic webhook。
          地址只存服务器、界面只显示脱敏版；推送失败只记日志，不影响任务。
        </p>
        {cfg?.configured && (
          <p className="modal-hint">已配置：{cfg.webhook_url_masked}（地址框留空保存不会改它）</p>
        )}
        <label>Webhook 地址{cfg?.configured ? '（填新地址才覆盖）' : ''}
          <input value={url} placeholder="https://…（飞书/企微群机器人 webhook）"
            onChange={(e) => setUrl(e.target.value)} />
        </label>
        <label>格式
          <select value={format} onChange={(e) => setFormat(e.target.value as NotifyFormat)}>
            <option value="feishu">飞书群机器人</option>
            <option value="wecom">企业微信群机器人</option>
            <option value="generic">generic（JSON：event/title/text）</option>
          </select>
        </label>
        <div>
          <div className="check-detail-sec-title">推送事件</div>
          <div className="biz-card-tasks">
            {NOTIFY_EVENT_LABELS.map(({ key, label }) => (
              <label key={key} className="notify-event-check">
                <input type="checkbox" checked={events[key]}
                  onChange={(e) => setEvents({ ...events, [key]: e.target.checked })} />
                {label}
              </label>
            ))}
          </div>
        </div>
      </div>
      <div className="form-actions">
        {cfg?.configured && (
          <button className="btn btn-ghost-danger" disabled={busy}
            onClick={() => void clearUrl()}>清除地址</button>
        )}
        <button className="btn" disabled={busy || !cfg?.configured}
          title={cfg?.configured ? '用已保存的地址/格式发一条测试' : '先保存地址再发测试'}
          onClick={() => void sendTest()}>发测试消息</button>
        <button className="btn" onClick={onClose}>关闭</button>
        <button className="btn btn-primary" disabled={busy} onClick={() => void save()}>
          {busy ? '保存中…' : '保存'}
        </button>
      </div>
    </Modal>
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
  const [tagsOpen, setTagsOpen] = useState(false);
  const [composerOpen, setComposerOpen] = useState(false);
  const taRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    setSelectedTags(channel.default_tags || []);
  }, [channel.id, channel.default_tags]);

  const tagPool = useMemo(() => {
    // 标签清洗：去空白/大小写去重，丢弃 All、含分隔符的长串等脏标签
    const seen = new Map<string, string>();
    const add = (raw: string) => {
      const t = (raw || '').trim();
      if (!t || t.length > 16 || /[、，,;；/\\|\s]/.test(t)) return;
      const key = t.toLowerCase();
      if (key === 'all') return;
      if (!seen.has(key)) seen.set(key, /^[a-z0-9_-]+$/i.test(t) ? key : t);
    };
    (channel.default_tags || []).forEach(add);
    agents.forEach((a) => (a.tags || []).forEach(add));
    return [...seen.values()].sort();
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
    <div className={`composer ${composerOpen ? 'composer-open' : ''}`}>
      <button className="composer-mobile-toggle only-mobile" onClick={() => setComposerOpen((v) => !v)}>
        {composerOpen ? '▾ 收起发任务' : '📋 发任务 / 发言'}
      </button>
      <div className="composer-body">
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
          <button className="composer-tags-label link-btn" onClick={() => setTagsOpen((v) => !v)}>
            {tagsOpen ? '▾' : '▸'} 能力要求{selectedTags.length > 0 ? `（已选 ${selectedTags.length}）` : ''}
          </button>
          {tagsOpen && tagPool.map((t) => (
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
        <div className="composer-textarea-wrap">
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
        </div>
        <button className="btn btn-primary btn-send" disabled={sending || uploading || (!text.trim() && attachments.length === 0)} onClick={() => void send()}>
          {sending ? '发送中…' : mode === 'task' ? '下发任务' : '发送'}
        </button>
      </div>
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
        const { token, role } = await api.login(password);
        setToken(token);
        setRole(role || 'leader');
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
