import { useCallback, useEffect, useMemo, useRef, useState } from "react";

// 积木派单：选类型 → 选执行者（类型默认带出，可改）→ 写需求 → 执行。
// 下方在办 / 等你拍板 / 已交付，卡片可展开看需求与结果。

type TaskType = {
  id: number; name: string; icon: string;
  default_agent_id: number | null; default_agent_name: string | null;
  channel_id: number | null; sort: number; enabled: boolean;
};

type Agent = {
  id: number; name: string; adapter: string; role: string; tags: string[];
  enabled: boolean; presence: string; presence_label: string;
  running: number; awaiting: number;
};

type Item = {
  id: number | null; exception_id?: number; title: string; status: string;
  kind?: string; agent_name: string | null; type_name?: string | null;
  body?: string | null; created_at: string | null; updated_at: string | null;
  finished_at: string | null; waiting_seconds: number | null;
  waiting_overdue: boolean; result: string | null; error: string | null;
  has_detail?: boolean;
  artifacts: { type?: string; url?: string }[];
};

type TaskDetail = {
  body: string | null; result: string | null; error: string | null;
  artifacts: { type?: string; url?: string }[];
};

type Overview = {
  ok: boolean; generated_at: string;
  counts: { in_progress: number; decisions: number; delivered: number;
    agents_online: number; agents_network_standby: number };
  in_progress: Item[]; decisions: Item[]; delivered: Item[];
  failed_recent: Item[];
  quota: { workers: Record<string, unknown>; updated_at: string | null };
};

const STATUS_LABEL: Record<string, string> = {
  queued: "排队中", claimed: "已认领", running: "执行中",
  awaiting_pmo: "待转发", pending_approval: "待审批", review: "待验收",
  blocked: "阻塞", exception: "例外待拍板", done: "已交付",
  failed: "失败", cancelled: "已取消",
};

const KIND_LABEL: Record<string, string> = {
  redline: "红线审批", review: "待验收", blocked: "阻塞",
  quota: "额度", verify_failed: "验收失败",
};

function authHeaders(): Record<string, string> {
  const token = localStorage.getItem("legion_token") || "";
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...authHeaders(), ...(init?.headers || {}) },
  });
  if (r.status === 401) throw new Error("UNAUTHORIZED");
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const b = (await r.json()) as { detail?: string };
      if (b.detail) msg = b.detail;
    } catch { /* ignore */ }
    throw new Error(msg);
  }
  return (await r.json()) as T;
}

function fmtTime(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtWait(sec: number | null): string {
  if (sec == null) return "";
  if (sec < 3600) return `已等 ${Math.max(1, Math.round(sec / 60))} 分钟`;
  return `已等 ${(sec / 3600).toFixed(1)} 小时`;
}

const DOT_CLASS: Record<string, string> = {
  done: "dot-done", running: "dot-running", claimed: "dot-running",
  queued: "dot-queued", awaiting_pmo: "dot-wait", pending_approval: "dot-wait",
  review: "dot-wait", exception: "dot-wait", blocked: "dot-wait",
  failed: "dot-failed", cancelled: "dot-failed",
};

function Row({ item, onDecide }: {
  item: Item;
  onDecide?: (id: number, action: "approve" | "reject") => void;
}) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [detailErr, setDetailErr] = useState("");
  const when = item.finished_at || item.updated_at || item.created_at;
  const expandable = Boolean(item.has_detail || item.body || item.result || item.error);
  const body = detail?.body ?? item.body;
  const result = detail?.result ?? item.result;
  const error = detail?.error ?? item.error;
  const artifacts = detail?.artifacts ?? item.artifacts;
  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && item.id != null && !detail && item.has_detail) {
      api<TaskDetail>(`/api/tasks/${item.id}`)
        .then(setDetail)
        .catch((e) => setDetailErr(`详情加载失败：${e instanceof Error ? e.message : String(e)}`));
    }
  };
  const label = item.kind ? KIND_LABEL[item.kind] || item.kind
    : STATUS_LABEL[item.status] || item.status;
  return (
    <div className={`row-wrap${item.waiting_overdue ? " overdue" : ""}`}>
      <div className="row" onClick={() => expandable && toggle()}
        style={{ cursor: expandable ? "pointer" : "default" }}
        title={`#${item.id ?? ""} ${item.title}（${label}）`}>
        <span className={`sdot ${DOT_CLASS[item.status] || "dot-queued"}`} />
        <span className="row-title">
          {item.id != null ? `#${item.id} ` : ""}{item.title}
        </span>
        {item.agent_name && <span className="row-agent">{item.agent_name}</span>}
        {item.waiting_seconds != null && (
          <span className={`row-time${item.waiting_overdue ? " warn" : ""}`}>
            {fmtWait(item.waiting_seconds)}
          </span>
        )}
        {when && <span className="row-time">{fmtTime(when)}</span>}
        {expandable && <span className="row-chev">{open ? "▲" : "▼"}</span>}
      </div>
      {onDecide && item.id != null && item.status === "pending_approval" && (
        <div className="decide-row compact">
          <button className="btn-approve" onClick={() => onDecide(item.id!, "approve")}>
            ✅ 批准执行
          </button>
          <button className="btn-reject" onClick={() => onDecide(item.id!, "reject")}>
            ❌ 不做
          </button>
        </div>
      )}
      {open && (
        <div className="row-detail">
          <div className="meta">
            <span className={`badge st-${item.status}`}>{label}</span>
            {item.type_name && <span className="type-tag">{item.type_name}</span>}
            {item.agent_name && <span>{item.agent_name}</span>}
            {when && <span>{fmtTime(when)}</span>}
          </div>
          {detailErr && <div className="err">{detailErr}</div>}
          {!detail && !detailErr && item.has_detail && !body && !result && !error && (
            <div className="detail">加载详情中…</div>
          )}
          {body && (
            <div className="detail"><div className="detail-label">需求</div>{body}</div>
          )}
          {error && <div className="err">{error}</div>}
          {result && (
            <div className="detail"><div className="detail-label">结果</div>{result}</div>
          )}
          {artifacts?.length > 0 && (
            <div className="meta">
              {artifacts.map((a, i) =>
                a.url ? (
                  <a key={i} href={a.url} target="_blank" rel="noreferrer">成果{i + 1}</a>
                ) : null,
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

const PAGE = 5;

function Column({ title, items, empty, hot, onDecide }: {
  title: string; items: Item[]; empty: string; hot?: boolean;
  onDecide?: (id: number, action: "approve" | "reject") => void;
}) {
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(items.length / PAGE));
  const cur = Math.min(page, pages - 1);
  const visible = items.slice(cur * PAGE, cur * PAGE + PAGE);
  return (
    <section className="col">
      <h2 className={hot && items.length > 0 ? "hot-title" : ""}>
        {title} <span className="count">{items.length}</span>
      </h2>
      {items.length === 0 ? (
        <div className="empty">{empty}</div>
      ) : (
        <>
          <div className="col-list">
            {visible.map((it, i) => (
              <Row key={it.id ?? `e${it.exception_id ?? i}`} item={it} onDecide={onDecide} />
            ))}
          </div>
          {pages > 1 && (
            <div className="pager">
              <button className="pager-btn" disabled={cur === 0}
                onClick={() => setPage(cur - 1)}>
                ← 上一页
              </button>
              <span className="pager-info">{cur + 1} / {pages}</span>
              <button className="pager-btn" disabled={cur >= pages - 1}
                onClick={() => setPage(cur + 1)}>
                下一页 →
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}

export default function App() {
  const [data, setData] = useState<Overview | null>(null);
  const [types, setTypes] = useState<TaskType[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [error, setError] = useState("");
  const [needLogin, setNeedLogin] = useState(false);
  const [password, setPassword] = useState("");
  const [typeId, setTypeId] = useState<number | null>(null);
  const [agentId, setAgentId] = useState<number | null>(null);
  const [agentTouched, setAgentTouched] = useState(false);
  const [need, setNeed] = useState("");
  const [sending, setSending] = useState(false);
  const [notice, setNotice] = useState("");
  const [showConfig, setShowConfig] = useState(false);
  const [newTypeName, setNewTypeName] = useState("");
  const [newTypeIcon, setNewTypeIcon] = useState("🧩");
  const noticeTimer = useRef<number | undefined>(undefined);

  const flash = useCallback((msg: string) => {
    setNotice(msg);
    window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(""), 6000);
  }, []);

  const load = useCallback(async () => {
    try {
      const [ov, tt, ag] = await Promise.all([
        api<Overview>("/api/overview"),
        api<TaskType[]>("/api/task-types"),
        api<Agent[]>("/api/agents"),
      ]);
      setData(ov);
      setTypes(tt.filter((t) => t.enabled));
      setAgents(ag);
      setNeedLogin(false);
      setError("");
      setTypeId((prev) => prev ?? tt.find((t) => t.enabled)?.id ?? null);
    } catch (e) {
      if (e instanceof Error && e.message === "UNAUTHORIZED") {
        setNeedLogin(true);
        setError("");
      } else {
        setError(`加载失败：${e instanceof Error ? e.message : String(e)}`);
      }
    }
  }, []);

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 15000);
    return () => clearInterval(t);
  }, [load]);

  const curType = useMemo(() => types.find((t) => t.id === typeId) || null, [types, typeId]);
  const enabledAgents = useMemo(() => agents.filter((a) => a.enabled), [agents]);

  useEffect(() => {
    if (!agentTouched) setAgentId(curType?.default_agent_id ?? null);
  }, [curType, agentTouched]);

  const pickType = (id: number) => {
    setTypeId(id);
    setAgentTouched(false);
  };

  const execute = async () => {
    const text = need.trim();
    if (!text) { flash("先写需求，再点执行"); return; }
    if (!curType) { flash("先选任务类型"); return; }
    const title = text.split("\n")[0].slice(0, 60);
    setSending(true);
    try {
      const task = await api<{ id: number; status: string; agent_name: string | null }>(
        "/api/tasks",
        {
          method: "POST",
          body: JSON.stringify({
            type_id: curType.id, title, body: text,
            assign_mode: agentId ? "mention" : "auto",
            agent_id: agentId, auto_accept: true,
          }),
        },
      );
      setNeed("");
      flash(
        task.status === "pending_approval"
          ? `任务 #${task.id} 命中红线，已进「等你拍板」，批准后才执行`
          : `任务 #${task.id} 已派给 ${task.agent_name || "自动认领"}，在下方看进度`,
      );
      void load();
    } catch (e) {
      flash(`派单失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setSending(false);
    }
  };

  const decide = async (id: number, action: "approve" | "reject") => {
    try {
      await api(`/api/tasks/${id}/${action}`, {
        method: "POST",
        body: JSON.stringify({ opinion: action === "approve" ? "积木页批准" : "积木页驳回" }),
      });
      flash(action === "approve" ? `任务 #${id} 已批准，开始执行` : `任务 #${id} 已取消`);
      void load();
    } catch (e) {
      flash(`操作失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const setDefaultAgent = async (tid: number, aid: number) => {
    try {
      await api(`/api/task-types/${tid}`, {
        method: "PATCH",
        body: JSON.stringify({ default_agent_id: aid }),
      });
      flash("默认分工已保存");
      void load();
    } catch (e) {
      flash(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const addType = async () => {
    if (!newTypeName.trim()) return;
    try {
      await api("/api/task-types", {
        method: "POST",
        body: JSON.stringify({ name: newTypeName.trim(), icon: newTypeIcon.trim() || "🧩" }),
      });
      setNewTypeName("");
      flash("类型已添加，在下方给它配默认执行者");
      void load();
    } catch (e) {
      flash(`添加失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const removeType = async (tid: number, name: string) => {
    if (!window.confirm(`删除类型「${name}」？历史任务不受影响。`)) return;
    try {
      await api(`/api/task-types/${tid}`, { method: "DELETE" });
      if (typeId === tid) setTypeId(null);
      void load();
    } catch (e) {
      flash(`删除失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const login = async () => {
    const r = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    if (!r.ok) { setError("登录失败，密码不对"); return; }
    const body = (await r.json()) as { token: string };
    localStorage.setItem("legion_token", body.token);
    setPassword("");
    void load();
  };

  if (needLogin) {
    return (
      <main className="wrap narrow">
        <h1>Agent 军团 · 积木派单</h1>
        <p className="sub">此部署未开启内网免登录，登录后使用。</p>
        <div className="login">
          <input type="password" placeholder="总领导密码" value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && void login()} />
          <button onClick={() => void login()}>登录</button>
        </div>
        {error && <div className="err">{error}</div>}
      </main>
    );
  }

  return (
    <main className="wrap">
      <header>
        <h1>🧩 Agent 军团 · 积木派单</h1>
        <p className="sub">
          选类型 → 选执行者 → 写需求 → 执行，结果在下方看
          {data &&
            ` · 更新于 ${fmtTime(data.generated_at)} · 在线 ${data.counts.agents_online} · 互联待命 ${data.counts.agents_network_standby}`}
        </p>
      </header>
      {error && <div className="err">{error}</div>}
      {notice && <div className="notice">{notice}</div>}

      <section className="builder">
        <div className="step">
          <div className="step-title">
            <span className="step-no">1</span> 这是什么类型的活？
          </div>
          <div className="chips">
            {types.map((t) => (
              <button key={t.id}
                className={`chip type-chip${t.id === typeId ? " active" : ""}`}
                onClick={() => pickType(t.id)}>
                <span className="chip-icon">{t.icon}</span>
                {t.name}
                {t.default_agent_name && (
                  <span className="chip-sub">默认 {t.default_agent_name}</span>
                )}
              </button>
            ))}
            {types.length === 0 && <div className="empty">加载类型中…</div>}
          </div>
        </div>

        <div className="step">
          <div className="step-title">
            <span className="step-no">2</span> 谁来执行？
            {curType?.default_agent_name && !agentTouched && (
              <span className="step-hint">已按「{curType.name}」默认分工带出，可改选</span>
            )}
            {agentTouched && <span className="step-hint">已手工改选</span>}
          </div>
          <div className="chips">
            <button className={`chip${agentId === null ? " active" : ""}`}
              onClick={() => { setAgentId(null); setAgentTouched(true); }}>
              🤖 自动认领
            </button>
            {enabledAgents.map((a) => (
              <button key={a.id}
                className={`chip${a.id === agentId ? " active" : ""}`}
                onClick={() => { setAgentId(a.id); setAgentTouched(true); }}
                title={a.role || a.adapter}>
                <span className={`dot pres-${a.presence}`} />
                {a.name}
                {curType?.default_agent_id === a.id && <span className="chip-sub">默认</span>}
                {a.running > 0 && <span className="chip-sub">在办 {a.running}</span>}
              </button>
            ))}
            {enabledAgents.length === 0 && <div className="empty">暂无启用成员</div>}
          </div>
        </div>

        <div className="step">
          <div className="step-title">
            <span className="step-no">3</span> 需求写清楚
          </div>
          <textarea className="need" rows={3}
            placeholder="比如：给乡野异闻录 EP09 写一版 60 秒口播文案，3 秒钩子，落点人心…"
            value={need} onChange={(e) => setNeed(e.target.value)} />
          <button className="btn-execute" disabled={sending} onClick={() => void execute()}>
            {sending ? "派单中…" : "▶ 开始执行"}
          </button>
        </div>
      </section>

      {!data && !error && <div className="empty">加载中…</div>}
      {data && (
        <div className="columns">
          <Column title="⏳ 等你拍板" items={data.decisions}
            empty="没有等你拍板的事" hot
            onDecide={(id, action) => void decide(id, action)} />
          <Column title="🔄 在办" items={data.in_progress} empty="当前没有在办任务" />
          <Column title="✅ 已交付" items={data.delivered} empty="还没有已交付任务" />
        </div>
      )}
      {data && data.failed_recent.length > 0 && (
        <Column title="最近失败/取消" items={data.failed_recent} empty="" />
      )}

      <section className="config">
        <button className="config-toggle" onClick={() => setShowConfig(!showConfig)}>
          ⚙️ 类型与默认分工 {showConfig ? "▲" : "▼"}
        </button>
        {showConfig && (
          <div className="config-body">
            {types.map((t) => (
              <div className="config-row" key={t.id}>
                <span className="config-name">{t.icon} {t.name}</span>
                <select value={t.default_agent_id ?? 0}
                  onChange={(e) => void setDefaultAgent(t.id, Number(e.target.value))}>
                  <option value={0}>（未配默认，自动认领）</option>
                  {enabledAgents.map((a) => (
                    <option key={a.id} value={a.id}>{a.name}</option>
                  ))}
                </select>
                <button className="btn-small danger"
                  onClick={() => void removeType(t.id, t.name)}>
                  删除
                </button>
              </div>
            ))}
            <div className="config-row add-row">
              <input className="icon-input" value={newTypeIcon} maxLength={4}
                onChange={(e) => setNewTypeIcon(e.target.value)} aria-label="图标" />
              <input className="name-input" placeholder="新类型名，如：自媒体文章"
                value={newTypeName} onChange={(e) => setNewTypeName(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void addType()} />
              <button className="btn-small" onClick={() => void addType()}>＋ 加类型</button>
            </div>
          </div>
        )}
      </section>
    </main>
  );
}
