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
  enabled: boolean; tier?: string; slot?: string; slot_label?: string;
  presence: string; presence_label: string;
  heartbeat_age_seconds?: number | null;
  quota?: Record<string, unknown> | number | string | null;
  last_failure?: { task_id: number; error: string | null; at: string | null } | null;
  running: number; awaiting: number;
};

type Item = {
  id: number | null; exception_id?: number; title: string; status: string;
  kind?: string; agent_id?: number | null; agent_name: string | null;
  type_name?: string | null; risk_note?: string | null;
  body?: string | null; created_at: string | null; updated_at: string | null;
  finished_at: string | null; waiting_seconds: number | null;
  waiting_overdue: boolean; result: string | null; error: string | null;
  duration_seconds?: number | null; duration_basis?: string | null;
  duration_final?: boolean; usage?: Record<string, number> | null;
  has_detail?: boolean;
  reviewed_at?: string | null;
  race?: RaceInfo | null;
  artifacts: { type?: string; url?: string; name?: string }[];
};

type RaceStage = {
  stage: string; stage_label: string; task_id: number;
  agent_name: string | null; status: string;
  result: string | null; error: string | null;
};

type RaceInfo = {
  enabled: boolean; stage: string; stage_label: string;
  failed_stage?: string | null; verdict?: string | null;
  stages?: RaceStage[];
  mechanical?: { ok: boolean; detail: string } | null;
};

type Snapshot = {
  id: string; created_at: string; label: string;
  files: number; bytes: number;
};

type Steer = {
  id: number; content: string; state: string; channel: string; note: string;
  created_at: string; delivered_at: string | null;
};

type TaskDetail = {
  body: string | null; result: string | null; error: string | null;
  status?: string; agent_id?: number | null; agent_name?: string | null;
  risk_note?: string | null; steers?: Steer[];
  events?: { id: number; kind: string; detail: string; created_at: string }[];
  duration_seconds?: number | null; duration_basis?: string | null;
  duration_final?: boolean; usage?: Record<string, number> | null;
  race?: RaceInfo | null;
  shadow?: { available: boolean; reason: string | null;
             target_task_id?: number; keep?: number } | null;
  native?: NativeEntry | null;
  agent_slot?: string | null; wanted_slot?: string | null;
  handoff?: { path: string; files: { path: string; size: number }[] } | null;
  diff_summary?: DiffSummary | null;
  reviewed_at?: string | null;
  artifacts: { type?: string; url?: string; name?: string }[];
};

type NativeEntry = {
  kind: string; label: string; agent_name: string; adapter: string;
  lines: { label: string; value: string; copy: boolean }[];
};

type DiffSummary = {
  from_label?: string | null; to_label?: string | null;
  added: string[]; removed: string[]; changed: string[];
  added_count: number; removed_count: number; changed_count: number;
};

type QuotaBoard = {
  generated_at: string;
  agents: {
    id: number; name: string; adapter: string; enabled: boolean;
    tier: string; slot: string; slot_label: string;
    presence: string; presence_label: string;
    quota: Record<string, unknown> | number | string | null;
    last_failure: { task_id: number; error: string | null } | null;
    running: number; awaiting: number;
    today_done: number | null; success_rate: number | null;
  }[];
  worker_quota: { workers: Record<string, unknown>;
                  updated_at: string | null };
  video: null | {
    available: number; total: number; error: string | null;
    note: string;
    accounts: {
      label: string; cooling: boolean; cooldown_left_s: number | null;
      cooldown_reason?: string | null; weekly_pct?: number | null;
      video_7d_count?: number | null;
    }[];
  };
  today: {
    date: string; done: number; failed: number; blocked: number;
    success_rate: number | null;
    error_distribution: { category: string; count: number }[];
  };
};

const SLOT_LABEL: Record<string, string> = {
  video: "🎬 视频槽", code: "💻 代码槽", writing: "✍️ 写作槽",
  flex: "🔀 机动槽",
};

// 任务类型→槽位（与后端同口径）：对应槽位优先推荐/认领
function typeSlot(name: string | null | undefined): string {
  const t = (name || "").toLowerCase();
  if (["视频", "生图", "图片", "video", "image"].some((k) => t.includes(k)))
    return "video";
  if (["代码", "开发", "code", "dev"].some((k) => t.includes(k)))
    return "code";
  if (["文章", "写作", "文案", "自媒体", "writing"].some((k) => t.includes(k)))
    return "writing";
  return "flex";
}

// 备用脱敏红线前端预检（与后端同规则的强敏感子集，建单时明示）
const SENSITIVE_RE = new RegExp(
  "-----BEGIN [A-Z ]*PRIVATE KEY-----|\\bsk-[A-Za-z0-9_-]{12,}"
  + "|\\bAKIA[0-9A-Z]{16}\\b|\\bghp_[A-Za-z0-9]{20,}"
  + "|/home/[^/\\s]+/|/root/|/Users/[^/\\s]+/|~/\\.ssh"
  + "|核心代码|内部机密|不得外发|禁止外发"
  + "|\\b(api[_-]?key|access[_-]?token|token|password|passwd|secret)"
  + "\\s*[:=]\\s*[^\\s]{6,}", "i");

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
  failed: "失败", cancelled: "已取消", superseded: "已转交",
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

function fmtDuration(sec: number | null | undefined): string {
  if (sec == null) return "";
  if (sec < 60) return `${sec} 秒`;
  if (sec < 3600) return `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`;
  return `${(sec / 3600).toFixed(1)} 小时`;
}

const QUOTA_LABEL: Record<string, string> = {
  quota_weekly: "周额度", quota_extra: "额外额度", weekly: "周额度",
  extra: "额外", balance: "余额", remaining: "剩余", quota: "额度",
};

// 额度只显示数据源里真实有的数值字段，没有就不显示（不编造）
function fmtQuota(q: Agent["quota"]): string {
  if (q == null) return "";
  if (typeof q === "number" || typeof q === "string") return `额度 ${q}`;
  const parts: string[] = [];
  for (const [k, v] of Object.entries(q)) {
    if (typeof v !== "number") continue;
    parts.push(`${QUOTA_LABEL[k] || k} ${v}`);
    if (parts.length >= 2) break;
  }
  return parts.join(" · ");
}

// 额度数值全为 0 视为余额不足（默认阵容避开）；无数据不猜
function quotaExhausted(q: Agent["quota"]): boolean {
  if (q == null) return false;
  if (typeof q === "number") return q <= 0;
  if (typeof q === "string") return false;
  const nums = Object.values(q).filter(
    (v): v is number => typeof v === "number");
  return nums.length > 0 && nums.every((v) => v <= 0);
}

const MEDIA_ADAPTERS = ["openai_video", "openai_image", "code_render"];

const DOT_CLASS: Record<string, string> = {
  done: "dot-done", running: "dot-running", claimed: "dot-running",
  queued: "dot-queued", awaiting_pmo: "dot-wait", pending_approval: "dot-wait",
  review: "dot-wait", exception: "dot-wait", blocked: "dot-wait",
  failed: "dot-failed", cancelled: "dot-failed",
};

const ACTIONABLE = ["queued", "claimed", "running", "awaiting_pmo", "blocked"];

// 轻量 Markdown 渲染（审阅区左栏）：先转义再套标题/粗体/代码/列表/链接，
 // 不引入依赖、不执行原始 HTML。
function mdInline(text: string, keyPrefix: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:[^)\s]+\))/g);
  return parts.map((part, i) => {
    const k = `${keyPrefix}-${i}`;
    if (part.startsWith("**") && part.endsWith("**"))
      return <strong key={k}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`"))
      return <code key={k}>{part.slice(1, -1)}</code>;
    const link = part.match(/^\[([^\]]+)\]\((https?:[^)\s]+)\)$/);
    if (link)
      return <a key={k} href={link[2]} target="_blank" rel="noreferrer">{link[1]}</a>;
    return <span key={k}>{part}</span>;
  });
}

function Md({ text }: { text: string }) {
  const lines = text.split("\n");
  const out: React.ReactNode[] = [];
  let code: string[] | null = null as string[] | null;
  lines.forEach((line, i) => {
    if (line.trim().startsWith("```")) {
      if (code) {
        out.push(<pre key={i} className="md-code">{code.join("\n")}</pre>);
        code = null;
      } else code = [];
      return;
    }
    if (code) { code.push(line); return; }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      out.push(<div key={i} className={`md-h md-h${h[1].length}`}>
        {mdInline(h[2], `h${i}`)}</div>);
      return;
    }
    const li = line.match(/^\s*[-*]\s+(.*)$/);
    if (li) {
      out.push(<div key={i} className="md-li">• {mdInline(li[1], `l${i}`)}</div>);
      return;
    }
    if (!line.trim()) { out.push(<div key={i} className="md-gap" />); return; }
    out.push(<div key={i} className="md-p">{mdInline(line, `p${i}`)}</div>);
  });
  if (code) out.push(<pre key="tail" className="md-code">{code.join("\n")}</pre>);
  return <div className="md">{out}</div>;
}

function artifactKind(url: string): "video" | "image" | "link" {
  const u = url.toLowerCase().split("?")[0];
  if (/\.(mp4|webm|mov|m4v)$/.test(u)) return "video";
  if (/\.(png|jpe?g|webp|gif|avif)$/.test(u)) return "image";
  return "link";
}

function Row({ item, onDecide, agents, onChanged }: {
  item: Item;
  onDecide?: (id: number, action: "approve" | "reject") => void;
  agents?: Agent[];
  onChanged?: (msg: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [detailErr, setDetailErr] = useState("");
  const [steerText, setSteerText] = useState("");
  const [switchId, setSwitchId] = useState<number | null>(null);
  const [reviewOpinion, setReviewOpinion] = useState("");
  const [peerId, setPeerId] = useState<number | null>(null);
  const [snaps, setSnaps] = useState<Snapshot[] | null>(null);
  const [snapErr, setSnapErr] = useState("");
  const [busy, setBusy] = useState(false);
  const when = item.finished_at || item.updated_at || item.created_at;
  const actionable = item.id != null && ACTIONABLE.includes(item.status);
  const expandable = Boolean(item.has_detail || item.body || item.result
    || item.error || actionable || item.status === "pending_approval"
    || item.race || item.type_name === "代码开发");
  const body = detail?.body ?? item.body;
  const result = detail?.result ?? item.result;
  const error = detail?.error ?? item.error;
  const artifacts = detail?.artifacts ?? item.artifacts;
  const riskNote = detail?.risk_note ?? item.risk_note;
  const loadDetail = () => {
    if (item.id == null) return;
    api<TaskDetail>(`/api/tasks/${item.id}`)
      .then((d) => {
        setDetail(d);
        if (d.shadow?.available) {
          api<{ snapshots: Snapshot[] }>(`/api/tasks/${item.id}/snapshots`)
            .then((r) => setSnaps(r.snapshots))
            .catch((e) => setSnapErr(
              `快照列表加载失败：${e instanceof Error ? e.message : String(e)}`));
        }
      })
      .catch((e) => setDetailErr(`详情加载失败：${e instanceof Error ? e.message : String(e)}`));
  };
  const doSnapshot = async () => {
    if (item.id == null) return;
    setBusy(true);
    try {
      const r = await api<{ snapshots: Snapshot[] }>(
        `/api/tasks/${item.id}/snapshots`,
        { method: "POST", body: JSON.stringify({ label: "手动快照" }) });
      setSnaps(r.snapshots);
      onChanged?.(`任务 #${item.id} 已快照工作区`);
    } catch (e) {
      onChanged?.(`快照失败：${e instanceof Error ? e.message : String(e)}`);
    } finally { setBusy(false); }
  };
  const doRollback = async (snap: Snapshot) => {
    if (item.id == null) return;
    if (!window.confirm(
      `回滚任务 #${item.id} 的工作区到快照「${snap.label}」`
      + `（${fmtTime(snap.created_at)}，${snap.files} 个文件）？`
      + "只恢复该任务目录；回滚前会自动再快照当前状态，可再滚回来。")) return;
    setBusy(true);
    try {
      const r = await api<{ snapshots: Snapshot[] }>(
        `/api/tasks/${item.id}/snapshots/${snap.id}/rollback`,
        { method: "POST", body: "{}" });
      setSnaps(r.snapshots);
      onChanged?.(`任务 #${item.id} 工作区已回滚到「${snap.label}」`);
      loadDetail();
    } catch (e) {
      onChanged?.(`回滚失败：${e instanceof Error ? e.message : String(e)}`);
    } finally { setBusy(false); }
  };
  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && !detail) loadDetail();
  };
  const sendSteer = async () => {
    const content = steerText.trim();
    if (!content || item.id == null) return;
    setBusy(true);
    try {
      const r = await api<{ delivery_note: string }>(`/api/tasks/${item.id}/steer`, {
        method: "POST", body: JSON.stringify({ content }),
      });
      setSteerText("");
      onChanged?.(`任务 #${item.id} 追加指令：${r.delivery_note}`);
      loadDetail();
    } catch (e) {
      onChanged?.(`追加失败：${e instanceof Error ? e.message : String(e)}`);
    } finally { setBusy(false); }
  };
  const origAgentId = detail?.agent_id ?? item.agent_id ?? null;
  const origAvailable = origAgentId != null
    && (agents || []).some((a) => a.id === origAgentId);
  // 粘性会话：续跑默认锁原执行者（不可用才需另选）
  const effectiveSwitchId = switchId ?? (origAvailable ? origAgentId : null);
  const doSwitch = async () => {
    if (item.id == null || effectiveSwitchId == null) return;
    const target = (agents || []).find((a) => a.id === effectiveSwitchId);
    const sticky = effectiveSwitchId === origAgentId;
    if (!window.confirm(
      sticky
        ? `任务 #${item.id} 由原执行者「${target?.name || ""}」续跑（粘性会话）？`
          + "会生成标准交接包，原卡标记已转交防重复执行。"
        : `把任务 #${item.id} 换给「${target?.name || ""}」续跑？`
          + "原卡会标记已转交并停止推进（防重复执行），"
          + "自动生成标准交接包，下一棒读包续跑。")) return;
    setBusy(true);
    try {
      const r = await api<{ note: string }>(`/api/tasks/${item.id}/switch`, {
        method: "POST",
        body: JSON.stringify({ agent_id: effectiveSwitchId }),
      });
      onChanged?.(r.note);
    } catch (e) {
      onChanged?.(`换执行者失败：${e instanceof Error ? e.message : String(e)}`);
    } finally { setBusy(false); }
  };
  const doArtifactReview = async (action: "confirm" | "return" | "peer") => {
    if (item.id == null) return;
    if (action === "return" && !reviewOpinion.trim()) {
      onChanged?.("打回重做请先写意见");
      return;
    }
    if (action === "peer" && peerId == null) {
      onChanged?.("转交评审请先选评审执行者");
      return;
    }
    setBusy(true);
    try {
      const r = await api<{ note: string }>(
        `/api/tasks/${item.id}/artifact-review`, {
          method: "POST",
          body: JSON.stringify({
            action, opinion: reviewOpinion.trim(), agent_id: peerId }),
        });
      setReviewOpinion("");
      onChanged?.(r.note);
      loadDetail();
    } catch (e) {
      onChanged?.(`审阅操作失败：${e instanceof Error ? e.message : String(e)}`);
    } finally { setBusy(false); }
  };
  const downloadHandoff = async (path: string) => {
    if (item.id == null) return;
    try {
      const r = await fetch(
        `/api/tasks/${item.id}/handoff/files/${path}`,
        { headers: authHeaders() });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const blob = await r.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = path.split("/").pop() || path;
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) {
      onChanged?.(`下载交接包文件失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };
  const copyText = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      onChanged?.(`已复制：${value}`);
    } catch {
      onChanged?.(`复制失败，请手动复制：${value}`);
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
        {item.race && (
          <span className="race-badge">⚔️ Race · {item.race.stage_label}</span>
        )}
        {item.agent_name && <span className="row-agent">{item.agent_name}</span>}
        {item.waiting_seconds != null && (
          <span className={`row-time${item.waiting_overdue ? " warn" : ""}`}>
            {fmtWait(item.waiting_seconds)}
          </span>
        )}
        {when && <span className="row-time">{fmtTime(when)}</span>}
        {expandable && <span className="row-chev">{open ? "▲" : "▼"}</span>}
      </div>
      {item.status === "pending_approval" && riskNote && (
        <div className="risk-note">⚠️ 风险：{riskNote}</div>
      )}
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
            {(detail?.reviewed_at ?? item.reviewed_at) && (
              <span className="reviewed-badge">✅ 已确认交付</span>
            )}
          </div>
          {(detail?.duration_seconds ?? item.duration_seconds) != null && (
            <div className="cost-line">
              🧾 成本账：执行者 {detail?.agent_name ?? item.agent_name ?? "未指派"}
              {" · "}{(detail?.duration_final ?? item.duration_final) ? "耗时" : "已耗时"}{" "}
              {fmtDuration(detail?.duration_seconds ?? item.duration_seconds)}
              （{(detail?.duration_basis ?? item.duration_basis) === "claimed_to_finished"
                ? "认领→完成" : "创建→完成"}）
              {(detail?.usage ?? item.usage) && (
                <> · 用量 {Object.entries(detail?.usage ?? item.usage ?? {})
                  .map(([k, v]) => `${k} ${v}`).join(" · ")}</>
              )}
            </div>
          )}
          {detail?.native && (
            <div className="native-box">
              <span className="detail-label">🧭 {detail.native.label}</span>
              {detail.native.lines.map((ln, i) => (
                <span key={i} className="native-line">
                  {ln.label}：<code>{ln.value}</code>
                  {ln.copy && (
                    <button className="btn-mini"
                      onClick={() => void copyText(ln.value)}>复制</button>
                  )}
                </span>
              ))}
            </div>
          )}
          {detail?.handoff && (
            <div className="handoff-box">
              <div className="detail-label">
                📦 交接包 <code>{detail.handoff.path}</code>
              </div>
              {detail.handoff.files.map((f) => (
                <div key={f.path} className="snap-item">
                  <span className="snap-label">{f.path}</span>
                  <span className="steer-note">{f.size} 字节</span>
                  <button className="btn-small"
                    onClick={() => void downloadHandoff(f.path)}>
                    下载
                  </button>
                </div>
              ))}
            </div>
          )}
          {detailErr && <div className="err">{detailErr}</div>}
          {!detail && !detailErr && item.has_detail && !body && !result && !error && (
            <div className="detail">加载详情中…</div>
          )}
          {body && (
            <div className="detail"><div className="detail-label">需求</div>{body}</div>
          )}
          {error && <div className="err">{error}</div>}
          {(item.status === "done" || item.status === "review") ? (
            <div className="review-zone">
              <div className="review-left">
                <div className="detail-label">📄 结果（Markdown）</div>
                {result ? <Md text={result} />
                  : <div className="detail">（无结果文本）</div>}
                {detail?.diff_summary && (
                  <div className="diff-box">
                    <div className="detail-label">
                      🔍 与上一快照差异
                      {detail.diff_summary.from_label
                        ? `（${detail.diff_summary.from_label} → ${detail.diff_summary.to_label || "最新"}）`
                        : ""}
                    </div>
                    <div className="diff-line">
                      新增 {detail.diff_summary.added_count} · 修改{" "}
                      {detail.diff_summary.changed_count} · 删除{" "}
                      {detail.diff_summary.removed_count}
                    </div>
                    {detail.diff_summary.added.map((f) => (
                      <div key={`a-${f}`} className="diff-add">+ {f}</div>))}
                    {detail.diff_summary.changed.map((f) => (
                      <div key={`c-${f}`} className="diff-chg">~ {f}</div>))}
                    {detail.diff_summary.removed.map((f) => (
                      <div key={`r-${f}`} className="diff-del">- {f}</div>))}
                  </div>
                )}
              </div>
              <div className="review-right">
                <div className="detail-label">🖼️ 产物预览</div>
                {(!artifacts || artifacts.length === 0) && (
                  <div className="detail">无产物文件</div>
                )}
                {(artifacts || []).map((a, i) => {
                  if (!a.url) return null;
                  const kind = artifactKind(a.url);
                  return (
                    <div key={i} className="artifact-item">
                      {kind === "video" && (
                        <video className="artifact-media" controls
                          preload="metadata" src={a.url} />
                      )}
                      {kind === "image" && (
                        <img className="artifact-media" src={a.url}
                          alt={a.name || `成果${i + 1}`} loading="lazy" />
                      )}
                      <a href={a.url} target="_blank" rel="noreferrer">
                        {a.name || `成果${i + 1}`}
                      </a>
                    </div>
                  );
                })}
              </div>
              <div className="review-actions">
                <input className="steer-input"
                  placeholder="审阅意见（打回重做必填，确认/评审可选）"
                  value={reviewOpinion}
                  onChange={(e) => setReviewOpinion(e.target.value)} />
                <div className="review-btns">
                  <button className="btn-small" disabled={busy}
                    onClick={() => void doArtifactReview("confirm")}>
                    ✅ 确认交付
                  </button>
                  <button className="btn-small" disabled={busy}
                    onClick={() => void doArtifactReview("return")}>
                    ↩️ 打回重做
                  </button>
                  <select className="switch-select" value={peerId ?? 0}
                    onChange={(e) =>
                      setPeerId(Number(e.target.value) || null)}>
                    <option value={0}>转交评审选执行者…</option>
                    {(agents || []).map((a) => (
                      <option key={a.id} value={a.id}>{a.name}</option>
                    ))}
                  </select>
                  <button className="btn-small"
                    disabled={busy || peerId == null}
                    onClick={() => void doArtifactReview("peer")}>
                    👀 转交评审
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <>
              {result && (
                <div className="detail">
                  <div className="detail-label">结果</div>{result}
                </div>
              )}
              {artifacts?.length > 0 && (
                <div className="meta">
                  {artifacts.map((a, i) =>
                    a.url ? (
                      <a key={i} href={a.url} target="_blank"
                        rel="noreferrer">成果{i + 1}</a>
                    ) : null,
                  )}
                </div>
              )}
            </>
          )}
          {detail?.race?.stages && detail.race.stages.length > 0 && (
            <div className="race-stages">
              <div className="detail-label">
                ⚔️ Race 对抗流程（{detail.race.stage_label}
                {detail.race.verdict === "pass" ? " · 验收通过" : ""}
                {detail.race.verdict === "fail" ? " · 验收不通过" : ""}）
                {detail.race.mechanical && (
                  <> · 机械检查{detail.race.mechanical.ok ? "✅" : "❌"}
                    {detail.race.mechanical.detail}</>
                )}
              </div>
              {detail.race.stages.map((st) => (
                <details key={st.stage} className="race-stage">
                  <summary>
                    <span className={`badge st-${st.status}`}>
                      {STATUS_LABEL[st.status] || st.status}
                    </span>
                    {st.stage_label}
                    {st.agent_name && <span className="row-agent">{st.agent_name}</span>}
                    <span className="steer-note">子任务 #{st.task_id}</span>
                  </summary>
                  {st.error && <div className="err">{st.error}</div>}
                  {st.result && <div className="detail">{st.result}</div>}
                  {!st.result && !st.error && (
                    <div className="detail">（暂无结果）</div>
                  )}
                </details>
              ))}
            </div>
          )}
          {detail?.shadow?.available && (
            <div className="shadow-box">
              <div className="detail-label">
                📸 工作区快照（task-{detail.shadow.target_task_id}，
                每轮执行前自动快照，保留最近 {detail.shadow.keep ?? 5} 个；
                回滚只恢复该目录）
              </div>
              {snapErr && <div className="err">{snapErr}</div>}
              {snaps === null && !snapErr && (
                <div className="detail">加载快照中…</div>
              )}
              {snaps !== null && snaps.length === 0 && (
                <div className="detail">暂无快照（容器智能体执行前会自动建）</div>
              )}
              {(snaps || []).map((snap) => (
                <div key={snap.id} className="snap-item">
                  <span className="snap-label">{snap.label}</span>
                  <span className="steer-note">
                    {fmtTime(snap.created_at)} · {snap.files} 文件
                  </span>
                  <button className="btn-small" disabled={busy}
                    onClick={() => void doRollback(snap)}>
                    ↩ 回滚到此
                  </button>
                </div>
              ))}
              <button className="btn-small" disabled={busy}
                onClick={() => void doSnapshot()}>
                📸 立即快照
              </button>
            </div>
          )}
          {detail?.steers && detail.steers.length > 0 && (
            <div className="steer-list">
              <div className="detail-label">中途追加指令</div>
              {detail.steers.map((st) => (
                <div key={st.id} className="steer-item">
                  <span className={st.state === "delivered" ? "steer-ok" : "steer-wait"}>
                    {st.state === "delivered" ? "✅ 已送达" : "📝 已记录，待执行者查看"}
                  </span>
                  <span>{st.content}</span>
                  <span className="steer-note">{st.note}</span>
                </div>
              ))}
            </div>
          )}
          {actionable && (
            <div className="steer-form">
              <input className="steer-input" placeholder="中途追加指令，如：结论提前、产物换目录…"
                value={steerText} onChange={(e) => setSteerText(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void sendSteer()} />
              <button className="btn-small" disabled={busy || !steerText.trim()}
                onClick={() => void sendSteer()}>
                发送
              </button>
            </div>
          )}
          {actionable && agents && agents.length > 0 && (
            <div className="switch-form">
              <select className="switch-select"
                value={effectiveSwitchId ?? 0}
                onChange={(e) => setSwitchId(Number(e.target.value) || null)}>
                {!origAvailable && (
                  <option value={0}>原执行者不可用，选续跑执行者…</option>
                )}
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                    {a.id === origAgentId ? "（原执行者 · 粘性默认）" : ""}
                  </option>
                ))}
              </select>
              <button className="btn-small"
                disabled={busy || effectiveSwitchId == null}
                onClick={() => void doSwitch()}>
                {effectiveSwitchId === origAgentId ? "原执行者续跑" : "换人续跑"}
              </button>
            </div>
          )}
          {detail?.events && detail.events.length > 0 && (
            <details className="event-log">
              <summary>事件日志（{detail.events.length}）</summary>
              {detail.events.slice(-15).map((e) => (
                <div key={e.id} className="event-item">
                  <span className="event-time">{fmtTime(e.created_at)}</span>
                  <span className="event-kind">{e.kind}</span>
                  <span>{e.detail}</span>
                </div>
              ))}
            </details>
          )}
        </div>
      )}
    </div>
  );
}

const PAGE = 5;

function Column({ title, items, empty, hot, onDecide, agents, onChanged }: {
  title: string; items: Item[]; empty: string; hot?: boolean;
  onDecide?: (id: number, action: "approve" | "reject") => void;
  agents?: Agent[];
  onChanged?: (msg: string) => void;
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
              <Row key={it.id ?? `e${it.exception_id ?? i}`} item={it} onDecide={onDecide}
                agents={agents} onChanged={onChanged} />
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

function AgentChip({ a, active, isDefault, recommended, onPick }: {
  a: Agent; active: boolean; isDefault: boolean;
  recommended?: boolean; onPick: () => void;
}) {
  const quota = fmtQuota(a.quota);
  const fail = a.last_failure?.error || "";
  const health = [a.presence_label, quota,
    a.running > 0 ? `在办 ${a.running}` : ""].filter(Boolean).join(" · ");
  return (
    <button className={`chip agent-chip${active ? " active" : ""}`} onClick={onPick}
      title={[a.role || a.adapter, fail ? `最近失败 #${a.last_failure?.task_id}：${fail}` : ""]
        .filter(Boolean).join("\n")}>
      <span className="agent-chip-top">
        <span className={`dot pres-${a.presence}`} />
        {a.name}
        {isDefault && <span className="chip-sub">默认</span>}
        {recommended && <span className="chip-sub rec">⭐ 槽位推荐</span>}
        <span className="chip-sub">{SLOT_LABEL[a.slot || "flex"]}</span>
      </span>
      <span className="chip-health">{health}</span>
      {fail && <span className="chip-fail">⚠ {fail.length > 22 ? `${fail.slice(0, 22)}…` : fail}</span>}
    </button>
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
  const [raceOn, setRaceOn] = useState(false);
  const [raceA, setRaceA] = useState<number | null>(null);
  const [raceB, setRaceB] = useState<number | null>(null);
  const [raceSynth, setRaceSynth] = useState<number | null>(null);
  const [raceVerify, setRaceVerify] = useState<number | null>(null);
  const [showBackup, setShowBackup] = useState(false);
  const [showBoard, setShowBoard] = useState(false);
  const [board, setBoard] = useState<QuotaBoard | null>(null);
  const [boardErr, setBoardErr] = useState("");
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
  const mainAgents = useMemo(
    () => enabledAgents.filter((a) => a.tier !== "backup"), [enabledAgents]);
  const backupAgents = useMemo(
    () => enabledAgents.filter((a) => a.tier === "backup"), [enabledAgents]);
  const wantedSlot = typeSlot(curType?.name);
  const bySlot = useCallback((list: Agent[]) => [...list].sort((x, y) => {
    const rank = (a: Agent) => (wantedSlot !== "flex"
      && (a.slot || "flex") === wantedSlot ? 0
      : (a.slot || "flex") === "flex" ? 1 : 2);
    return rank(x) - rank(y);
  }), [wantedSlot]);
  const mainSorted = useMemo(() => bySlot(mainAgents), [bySlot, mainAgents]);
  const backupSorted = useMemo(
    () => bySlot(backupAgents), [bySlot, backupAgents]);
  const needSensitive = SENSITIVE_RE.test(need);
  const selectedAgent = enabledAgents.find((a) => a.id === agentId) || null;

  useEffect(() => {
    if (agentId != null && backupAgents.some((a) => a.id === agentId)) {
      setShowBackup(true);
    }
  }, [agentId, backupAgents]);

  useEffect(() => {
    if (!agentTouched) setAgentId(curType?.default_agent_id ?? null);
  }, [curType, agentTouched]);

  const isCodeType = curType?.name === "代码开发";
  // Race 可选执行者：启用且非媒体类；默认阵容从主力里挑，
  // 避开备用与余额不足/离线
  const raceOptions = useMemo(
    () => enabledAgents.filter((a) => !MEDIA_ADAPTERS.includes(a.adapter)),
    [enabledAgents]);
  useEffect(() => {
    if (!isCodeType) { setRaceOn(false); return; }
    const main = raceOptions.filter(
      (a) => a.tier !== "backup" && !quotaExhausted(a.quota)
        && a.presence !== "offline" && a.presence !== "disabled");
    const pool = main.length >= 2 ? main : raceOptions;
    const container = raceOptions.find((a) => a.adapter === "container_agent");
    setRaceA((prev) => prev ?? pool[0]?.id ?? null);
    setRaceB((prev) => prev ?? pool.find((a) => a.id !== pool[0]?.id)?.id ?? null);
    setRaceSynth((prev) => prev ?? container?.id ?? pool[0]?.id ?? null);
    setRaceVerify((prev) => prev
      ?? pool.find((a) => a.id !== (container?.id ?? pool[0]?.id))?.id
      ?? pool[0]?.id ?? null);
  }, [isCodeType, raceOptions]);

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
            assign_mode: raceOn ? "auto" : agentId ? "mention" : "auto",
            agent_id: raceOn ? null : agentId, auto_accept: true,
            race: raceOn,
            race_agent_ids: raceOn ? [raceA, raceB] : [],
            race_synth_agent_id: raceOn ? raceSynth : null,
            race_verify_agent_id: raceOn ? raceVerify : null,
          }),
        },
      );
      setNeed("");
      flash(
        task.status === "pending_approval"
          ? `任务 #${task.id} 命中红线，已进「等你拍板」，批准后才执行`
          : raceOn
            ? `⚔️ Race 任务 #${task.id} 已开始双方案对抗，在下方展开看各阶段`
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

  const onCardChanged = (msg: string) => {
    flash(msg);
    void load();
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

  const setTier = async (aid: number, tier: string) => {
    try {
      await api(`/api/agents/${aid}/tier`, {
        method: "PATCH", body: JSON.stringify({ tier }),
      });
      flash(tier === "backup" ? "已移到备用组" : "已移到主力组");
      void load();
    } catch (e) {
      flash(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const setSlot = async (aid: number, slot: string) => {
    try {
      await api(`/api/agents/${aid}/slot`, {
        method: "PATCH", body: JSON.stringify({ slot }),
      });
      flash(`槽位已改为${SLOT_LABEL[slot]}`);
      void load();
    } catch (e) {
      flash(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const toggleBoard = async () => {
    const next = !showBoard;
    setShowBoard(next);
    if (!next) return;
    setBoardErr("");
    try {
      setBoard(await api<QuotaBoard>("/api/quota-board"));
    } catch (e) {
      setBoardErr(`额度大盘加载失败：${e instanceof Error ? e.message : String(e)}`);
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
      <div className="board-bar">
        <button className="btn-small" onClick={() => void toggleBoard()}>
          📊 额度大盘 {showBoard ? "▲ 收起" : "▼ 展开"}
        </button>
        {board && showBoard && (
          <span className="steer-note">
            更新于 {fmtTime(board.generated_at)}
          </span>
        )}
      </div>
      {showBoard && (
        <section className="board">
          {boardErr && <div className="err">{boardErr}</div>}
          {!board && !boardErr && <div className="empty">加载大盘中…</div>}
          {board && (
            <>
              <div className="board-today">
                <strong>今日（{board.today.date}）</strong>
                <span>完成 {board.today.done}</span>
                <span>失败 {board.today.failed}</span>
                <span>阻塞 {board.today.blocked}</span>
                {board.today.success_rate != null && (
                  <span>
                    成功率 {Math.round(board.today.success_rate * 100)}%
                  </span>
                )}
                {board.today.error_distribution.map((e) => (
                  <span key={e.category} className="type-tag">
                    {e.category} ×{e.count}
                  </span>
                ))}
              </div>
              <div className="board-grid">
                {board.agents.filter((a) => a.enabled).map((a) => {
                  const quota = fmtQuota(a.quota);
                  return (
                    <div key={a.id} className="board-agent">
                      <div className="board-agent-top">
                        <span className={`dot pres-${a.presence}`} />
                        <strong>{a.name}</strong>
                        <span className="chip-sub">
                          {a.tier === "backup" ? "备用" : "主力"}
                        </span>
                        <span className="chip-sub">
                          {SLOT_LABEL[a.slot] || a.slot_label}
                        </span>
                      </div>
                      <div className="chip-health">
                        {[a.presence_label, quota,
                          a.running > 0 ? `在办 ${a.running}` : "",
                          a.today_done != null
                            ? `今日完成 ${a.today_done}` : "",
                          a.success_rate != null
                            ? `成功率 ${Math.round(a.success_rate * 100)}%`
                            : "",
                        ].filter(Boolean).join(" · ")}
                      </div>
                      {a.last_failure?.error && (
                        <div className="chip-fail">
                          ⚠ 最近失败：{a.last_failure.error.slice(0, 60)}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
              {Object.keys(board.worker_quota.workers).length > 0 && (
                <div className="board-pool">
                  <div className="detail-label">工人额度池</div>
                  {Object.entries(board.worker_quota.workers).map(
                    ([name, q]) => (
                      <span key={name} className="type-tag">
                        {name}：{fmtQuota(
                          q as Record<string, unknown>) || "—"}
                      </span>
                    ))}
                </div>
              )}
              {board.video && (
                <div className="board-pool">
                  <div className="detail-label">
                    🎬 视频账号池（可用 {board.video.available}/
                    {board.video.total}，{board.video.note}）
                  </div>
                  {board.video.error && (
                    <div className="err">{board.video.error}</div>
                  )}
                  {board.video.accounts.map((a, i) => (
                    <div key={i} className="snap-item">
                      <span className="snap-label">{a.label}</span>
                      <span className="steer-note">
                        {a.cooling
                          ? `冷却中${a.cooldown_left_s != null
                              ? `，还剩 ${fmtDuration(a.cooldown_left_s)}`
                              : ""}`
                          : "可用"}
                        {a.weekly_pct != null
                          ? ` · 周用量 ${a.weekly_pct}%` : ""}
                        {a.video_7d_count != null
                          ? ` · 近7天 ${a.video_7d_count} 条` : ""}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </section>
      )}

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
            {wantedSlot !== "flex" && (
              <span className="step-hint">
                本类活优先{SLOT_LABEL[wantedSlot]}（自动认领同口径）
              </span>
            )}
          </div>
          <div className="group-label">主力</div>
          <div className="chips">
            <button className={`chip${agentId === null ? " active" : ""}`}
              onClick={() => { setAgentId(null); setAgentTouched(true); }}>
              🤖 自动认领
            </button>
            {mainSorted.map((a) => (
              <AgentChip key={a.id} a={a} active={a.id === agentId}
                isDefault={curType?.default_agent_id === a.id}
                recommended={wantedSlot !== "flex"
                  && (a.slot || "flex") === wantedSlot}
                onPick={() => { setAgentId(a.id); setAgentTouched(true); }} />
            ))}
            {enabledAgents.length === 0 && <div className="empty">暂无启用成员</div>}
          </div>
          {backupAgents.length > 0 && (
            <>
              <button className="backup-toggle" onClick={() => setShowBackup(!showBackup)}>
                备用执行者（{backupAgents.length}）{showBackup ? "▲ 收起" : "▼ 展开"}
              </button>
              {showBackup && (
                <div className="chips backup-chips">
                  {backupSorted.map((a) => (
                    <AgentChip key={a.id} a={a} active={a.id === agentId}
                      isDefault={curType?.default_agent_id === a.id}
                      recommended={wantedSlot !== "flex"
                        && (a.slot || "flex") === wantedSlot}
                      onPick={() => { setAgentId(a.id); setAgentTouched(true); }} />
                  ))}
                </div>
              )}
            </>
          )}
        </div>

        <div className="step">
          <div className="step-title">
            <span className="step-no">3</span> 需求写清楚
          </div>
          {isCodeType && (
            <div className="race-box">
              <label className="race-toggle">
                <input type="checkbox" checked={raceOn}
                  onChange={(e) => setRaceOn(e.target.checked)} />
                ⚔️ Race 对抗模式
                <span className="step-hint">
                  双方案 → 互挑错 → 合成 → 独立验收（重要代码任务手动开，
                  默认关；约 4 倍消耗）
                </span>
              </label>
              {raceOn && (
                <div className="race-grid">
                  {([
                    ["方案 A", raceA, setRaceA],
                    ["方案 B", raceB, setRaceB],
                    ["合成", raceSynth, setRaceSynth],
                    ["验收", raceVerify, setRaceVerify],
                  ] as const).map(([label, val, setter]) => (
                    <label key={label} className="race-field">
                      <span>{label}</span>
                      <select value={val ?? 0}
                        onChange={(e) => setter(Number(e.target.value) || null)}>
                        {raceOptions.map((a) => (
                          <option key={a.id} value={a.id}>
                            {a.name}
                            {a.tier === "backup" ? "（备用）" : ""}
                            {quotaExhausted(a.quota) ? "（余额不足）" : ""}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
              )}
            </div>
          )}
          {needSensitive && selectedAgent?.tier === "backup" && (
            <div className="risk-note inline">
              🛡️ 需求含敏感内容（密钥样式/私有路径/核心代码标记），
              按脱敏红线禁止派给备用执行者「{selectedAgent.name}」，
              请改选主力执行者，或删掉敏感内容后再派备用。
            </div>
          )}
          {needSensitive && !selectedAgent && !raceOn && (
            <div className="risk-note inline">
              🛡️ 需求含敏感内容：自动认领将排除备用执行者，只在主力里选。
            </div>
          )}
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
            onDecide={(id, action) => void decide(id, action)}
            agents={enabledAgents} onChanged={onCardChanged} />
          <Column title="🔄 在办" items={data.in_progress} empty="当前没有在办任务"
            agents={enabledAgents} onChanged={onCardChanged} />
          <Column title="✅ 已交付" items={data.delivered} empty="还没有已交付任务"
            agents={enabledAgents} onChanged={onCardChanged} />
        </div>
      )}
      {data && data.failed_recent.length > 0 && (
        <Column title="最近失败/取消/转交" items={data.failed_recent} empty="" />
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
            <div className="config-sub">
              执行者分组与分槽（备用默认折叠；同类活优先对应槽位）
            </div>
            {enabledAgents.map((a) => (
              <div className="config-row" key={`tier-${a.id}`}>
                <span className="config-name">{a.name}</span>
                <select value={a.tier === "backup" ? "backup" : "main"}
                  onChange={(e) => void setTier(a.id, e.target.value)}
                  aria-label={`${a.name} 分组`}>
                  <option value="main">主力</option>
                  <option value="backup">备用</option>
                </select>
                <select value={a.slot || "flex"}
                  onChange={(e) => void setSlot(a.id, e.target.value)}
                  aria-label={`${a.name} 槽位`}>
                  <option value="video">🎬 视频槽</option>
                  <option value="code">💻 代码槽</option>
                  <option value="writing">✍️ 写作槽</option>
                  <option value="flex">🔀 机动槽</option>
                </select>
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
