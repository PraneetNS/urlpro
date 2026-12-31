import { FormEvent, useEffect, useState } from "react";

interface AdminReport {
  id: number;
  link_code: string;
  target_url: string;
  link_status: string;
  change_id: number | null;
  change_kind: string | null;
  change_before_excerpt: string | null;
  change_after_excerpt: string | null;
  change_dismissed: boolean | null;
  reason: string;
  created_at: string;
  resolved: boolean;
}

interface AdminMetrics {
  jobs_pending: number;
  jobs_running: number;
  jobs_failed: number;
  jobs_completed: number;
  stale_running_jobs: number;
  oldest_pending_age_seconds: number | null;
  links_total: number;
  links_active: number;
  links_dead: number;
  links_blocked: number;
  open_reports: number;
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";

export function AdminPage() {
  const [token, setToken] = useState("");
  const [authenticatedToken, setAuthenticatedToken] = useState<string | null>(null);
  const [reports, setReports] = useState<AdminReport[]>([]);
  const [metrics, setMetrics] = useState<AdminMetrics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [unblockCode, setUnblockCode] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let meta = document.querySelector<HTMLMetaElement>('meta[name="robots"]');
    const created = !meta;
    if (!meta) {
      meta = document.createElement("meta");
      meta.name = "robots";
      document.head.appendChild(meta);
    }
    const prev = meta.content;
    meta.content = "noindex, nofollow";
    return () => {
      if (created && meta && meta.parentNode) {
        meta.parentNode.removeChild(meta);
      } else if (meta) {
        meta.content = prev;
      }
    };
  }, []);

  async function loadReports(adminToken: string) {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/api/admin/reports`, {
        headers: { Authorization: `Bearer ${adminToken}` },
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(body.detail ?? `Admin request failed (HTTP ${res.status}).`);
      }
      const data = (await res.json()) as AdminReport[];
      setAuthenticatedToken(adminToken);
      setReports(data);
      const metricsRes = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/api/admin/metrics`, {
        headers: { Authorization: `Bearer ${adminToken}` },
      }).catch(() => null);
      if (metricsRes && metricsRes.ok) {
        setMetrics((await metricsRes.json()) as AdminMetrics);
      }
    } catch (err: unknown) {
      setAuthenticatedToken(null);
      setError(err instanceof Error ? err.message : "Could not load reports.");
    } finally {
      setLoading(false);
    }
  }

  async function handleLogin(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmed = token.trim();
    if (!trimmed) {
      setError("Admin token is required.");
      return;
    }
    await loadReports(trimmed);
  }

  async function runAction(path: string) {
    if (!authenticatedToken) {
      return;
    }
    setError(null);
    try {
      const res = await fetch(`${API_BASE_URL.replace(/\/$/, "")}${path}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${authenticatedToken}` },
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(body.detail ?? `Action failed (HTTP ${res.status}).`);
      }
      await loadReports(authenticatedToken);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Action failed.");
    }
  }

  return (
    <main className="rcpt-container">
      <header className="rcpt-header">
        <a href="/" className="rcpt-brand">
          ShortTrace Admin
        </a>
        <span className="rcpt-pill rcpt-pill-pending">Protected</span>
      </header>

      {!authenticatedToken ? (
        <form onSubmit={handleLogin} className="rcpt-card" style={{ display: "grid", gap: "0.75rem" }}>
          <label htmlFor="admin-token" style={{ fontWeight: 600 }}>
            Admin token
          </label>
          <input
            id="admin-token"
            type="password"
            required
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="Enter configured ADMIN_TOKEN"
            style={{
              padding: "0.65rem 0.75rem",
              fontSize: "1rem",
              borderRadius: "6px",
              border: "1px solid #cbd5e1",
              width: "100%",
            }}
          />
          <button type="submit" disabled={loading} className="rcpt-btn rcpt-btn-primary">
            {loading ? "Signing in…" : "Review reports"}
          </button>
        </form>
      ) : (
        <section aria-label="Open reports">
          {metrics && (
            <section aria-label="Job queue monitoring" className="rcpt-card">
              <div className="rcpt-meta" style={{ fontWeight: 600, marginBottom: "0.35rem" }}>
                Job queue &amp; system status
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(110px, 1fr))", gap: "0.5rem", fontSize: "0.85rem" }}>
                <div>Pending: <strong>{metrics.jobs_pending}</strong></div>
                <div>Running: <strong>{metrics.jobs_running}</strong></div>
                <div>Failed: <strong>{metrics.jobs_failed}</strong></div>
                <div>Stale locks: <strong>{metrics.stale_running_jobs}</strong></div>
                <div>Active links: <strong>{metrics.links_active}</strong></div>
                <div>Blocked: <strong>{metrics.links_blocked}</strong></div>
                <div>Dead: <strong>{metrics.links_dead}</strong></div>
                <div>Open reports: <strong>{metrics.open_reports}</strong></div>
              </div>
            </section>
          )}
          <form
            className="rcpt-card rcpt-form"
            onSubmit={(e) => {
              e.preventDefault();
              void runAction(
                `/api/admin/links/${encodeURIComponent(unblockCode.trim())}/unblock`,
              ).then(() => setUnblockCode(""));
            }}
          >
            <label>
              Unblock a link by its code
              <input
                className="rcpt-input"
                required
                value={unblockCode}
                onChange={(e) => setUnblockCode(e.target.value)}
              />
            </label>
            <p className="rcpt-meta">
              Threat lists will skip this link until its destination changes.
            </p>
            <button type="submit" className="rcpt-btn">
              Unblock link
            </button>
          </form>
          <div className="rcpt-header">
            <h1 className="rcpt-title" style={{ margin: 0 }}>
              Open reports ({reports.length})
            </h1>
            <button
              type="button"
              className="rcpt-btn"
              onClick={() => loadReports(authenticatedToken)}
            >
              Refresh
            </button>
          </div>

          {reports.length === 0 ? (
            <div className="rcpt-card">No open reports.</div>
          ) : (
            reports.map((rep) => (
              <article key={rep.id} className="rcpt-card">
                <div className="rcpt-header" style={{ marginBottom: "0.35rem" }}>
                  <span className="rcpt-pill rcpt-pill-changed">{rep.reason}</span>
                  <span className="rcpt-meta">
                    /{rep.link_code} ({rep.link_status})
                  </span>
                </div>
                <p className="rcpt-url">{rep.target_url}</p>
                {rep.change_id !== null && (
                  <div className="rcpt-excerpt-box rcpt-excerpt-before">
                    <div className="rcpt-meta">
                      Change #{rep.change_id} ({rep.change_kind ?? "edit"})
                    </div>
                    {rep.change_before_excerpt && <div>Before: {rep.change_before_excerpt}</div>}
                    {rep.change_after_excerpt && <div>After: {rep.change_after_excerpt}</div>}
                  </div>
                )}
                <div className="rcpt-actions">
                  {rep.change_id !== null && !rep.change_dismissed && (
                    <button
                      type="button"
                      className="rcpt-btn"
                      onClick={() => runAction(`/api/admin/changes/${rep.change_id}/dismiss`)}
                    >
                      Dismiss change
                    </button>
                  )}
                  {rep.link_status !== "blocked" && (
                    <button
                      type="button"
                      className="rcpt-btn"
                      onClick={() =>
                        runAction(`/api/admin/links/${encodeURIComponent(rep.link_code)}/block`)
                      }
                    >
                      Block link
                    </button>
                  )}
                  <button
                    type="button"
                    className="rcpt-btn"
                    onClick={() => runAction(`/api/admin/reports/${rep.id}/resolve`)}
                  >
                    Resolve
                  </button>
                </div>
              </article>
            ))
          )}
        </section>
      )}

      {error && (
        <div role="alert" className="rcpt-excerpt-box rcpt-excerpt-before" style={{ color: "#991b1b" }}>
          {error}
        </div>
      )}
    </main>
  );
}
