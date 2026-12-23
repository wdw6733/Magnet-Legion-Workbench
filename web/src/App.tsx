import { useCallback, useEffect, useState } from "react";

// 聊天优先只读一页：任务在聊天里下发与交付，这里只看全局。
// 无任何操作按钮；在办 / 等你拍板 / 已交付 / 额度，手机优先。

type Item = {
  id: number | null;
  exception_id?: number;
  title: string;
  status: string;
  kind?: string;
  agent_name: string | null;
  created_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
  waiting_seconds: number | null;
  waiting_overdue: boolean;
  result: string | null;
  error: string | null;
  artifacts: { type?: string; url?: string }[];
};

type Overview = {
  ok: boolean;
  generated_at: string;
  counts: {
    in_progress: number;
    decisions: number;
    delivered: number;
    agents_online: number;
    agents_network_standby: number;
  };
  in_progress: Item[];
  decisions: Item[];
  delivered: Item[];
  failed_recent: Item[];
  quota: { workers: Record<string, unknown>; updated_at: string | null };
};

const STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  claimed: "已认领",
  running: "执行中",
  awaiting_pmo: "待转发",
  pending_approval: "待审批",
  review: "待验收",
  blocked: "阻塞",
  exception: "例外待拍板",
  done: "已交付",
  failed: "失败",
  cancelled: "已取消",
};

const KIND_LABEL: Record<string, string> = {
  redline: "红线审批",
  review: "待验收",
  blocked: "阻塞",
  quota: "额度",
  verify_failed: "验收失败",
};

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

function quotaText(v: unknown): string {
  if (v == null) return "—";
  if (typeof v !== "object") return String(v);
  const o = v as Record<string, unknown>;
  const parts: string[] = [];
  for (const [k, val] of Object.entries(o)) {
    if (val == null || typeof val === "object") continue;
    parts.push(`${k}: ${val}`);
  }
  return parts.join(" · ") || "—";
}

function Card({ item }: { item: Item }) {
  const when = item.finished_at || item.updated_at || item.created_at;
  return (
    <div className={`card${item.waiting_overdue ? " overdue" : ""}`}>
      <div className="card-head">
        <span className="title">
          {item.id != null ? `#${item.id} ` : ""}
          {item.title}
        </span>
        <span className={`badge st-${item.status}`}>
          {item.kind ? KIND_LABEL[item.kind] || item.kind : STATUS_LABEL[item.status] || item.status}
        </span>
      </div>
      <div className="meta">
        {item.agent_name && <span>{item.agent_name}</span>}
        {when && <span>{fmtTime(when)}</span>}
        {item.waiting_seconds != null && (
          <span className={item.waiting_overdue ? "warn" : ""}>{fmtWait(item.waiting_seconds)}</span>
        )}
      </div>
      {item.error && <div className="err">{item.error}</div>}
      {item.result && <div className="result">{item.result}</div>}
      {item.artifacts?.length > 0 && (
        <div className="meta">
          {item.artifacts.map((a, i) =>
            a.url ? (
              <a key={i} href={a.url} target="_blank" rel="noreferrer">
                成果{i + 1}
              </a>
            ) : null,
          )}
        </div>
      )}
    </div>
  );
}

function Section({ title, items, empty }: { title: string; items: Item[]; empty: string }) {
  return (
    <section>
      <h2>
        {title} <span className="count">{items.length}</span>
      </h2>
      {items.length === 0 ? (
        <div className="empty">{empty}</div>
      ) : (
        items.map((it, i) => <Card key={it.id ?? `e${it.exception_id ?? i}`} item={it} />)
      )}
    </section>
  );
}

export default function App() {
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState<string>("");
  const [needLogin, setNeedLogin] = useState(false);
  const [password, setPassword] = useState("");

  const load = useCallback(async () => {
    try {
      const token = localStorage.getItem("legion_token") || "";
      const r = await fetch("/api/overview", {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (r.status === 401) {
        setNeedLogin(true);
        setError("");
        return;
      }
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setData((await r.json()) as Overview);
      setNeedLogin(false);
      setError("");
    } catch (e) {
      setError(`加载失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 30000);
    return () => clearInterval(t);
  }, [load]);

  const login = async () => {
    const r = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    if (!r.ok) {
      setError("登录失败，密码不对");
      return;
    }
    const body = (await r.json()) as { token: string };
    localStorage.setItem("legion_token", body.token);
    setPassword("");
    void load();
  };

  if (needLogin) {
    return (
      <main className="wrap narrow">
        <h1>Agent 军团 · 只读总览</h1>
        <p className="sub">此部署未开启免登录，登录后查看台账。</p>
        <div className="login">
          <input
            type="password"
            placeholder="总领导密码"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && void login()}
          />
          <button onClick={() => void login()}>登录查看</button>
        </div>
        {error && <div className="err">{error}</div>}
      </main>
    );
  }

  const workers = data ? Object.entries(data.quota.workers) : [];
  return (
    <main className="wrap">
      <header>
        <h1>Agent 军团 · 只读总览</h1>
        <p className="sub">
          任务在聊天里下发与交付，这里只看全局
          {data &&
            ` · 更新于 ${fmtTime(data.generated_at)} · 在线 ${data.counts.agents_online} · 互联待命 ${data.counts.agents_network_standby}`}
        </p>
      </header>
      {error && <div className="err">{error}</div>}
      {!data && !error && <div className="empty">加载中…</div>}
      {data && (
        <>
          <div className="summary">
            <div>
              <b>{data.counts.in_progress}</b>
              <span>在办</span>
            </div>
            <div className={data.counts.decisions > 0 ? "hot" : ""}>
              <b>{data.counts.decisions}</b>
              <span>等你拍板</span>
            </div>
            <div>
              <b>{data.counts.delivered}</b>
              <span>最近已交付</span>
            </div>
          </div>
          <Section title="等你拍板" items={data.decisions} empty="没有等你拍板的事" />
          <Section title="在办" items={data.in_progress} empty="当前没有在办任务" />
          <Section title="已交付" items={data.delivered} empty="还没有已交付任务" />
          {data.failed_recent.length > 0 && (
            <Section title="最近失败/取消" items={data.failed_recent} empty="" />
          )}
          <section>
            <h2>
              额度 <span className="count">{workers.length}</span>
            </h2>
            {workers.length === 0 ? (
              <div className="empty">暂无额度数据</div>
            ) : (
              workers.map(([name, v]) => (
                <div className="card" key={name}>
                  <div className="card-head">
                    <span className="title">{name}</span>
                  </div>
                  <div className="meta">{quotaText(v)}</div>
                </div>
              ))
            )}
            {data.quota.updated_at && (
              <div className="empty">额度数据更新于 {fmtTime(data.quota.updated_at)}</div>
            )}
          </section>
        </>
      )}
    </main>
  );
}
