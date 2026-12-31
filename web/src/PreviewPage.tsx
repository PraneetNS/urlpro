import { useEffect, useState } from "react";
import { downloadChangeCard } from "./changeCard";
import { computeWordDiff } from "./diffHighlight";

export interface ChangeItem {
  id: number;
  kind: string;
  before_excerpt: string | null;
  after_excerpt: string | null;
  importance: string;
  from_fetched_at: string | null;
  to_fetched_at: string | null;
  notice_worthy: boolean;
}

export interface RiskSummary {
  level: "low" | "caution" | "high";
  reasons: string[];
  checked_at: string;
}

export interface LinkPreviewData {
  code: string;
  target_url: string;
  status: string;
  state: "pending" | "unchanged" | "changed" | "dead" | "blocked" | "snapshot_skipped";
  created_at: string;
  next_check_at: string | null;
  snapshot_skip_reason: string | null;
  title: string | null;
  first_seen_at: string | null;
  last_checked_at: string | null;
  notice_worthy: boolean;
  risk?: RiskSummary | null;
  changes: ChangeItem[];
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";

const KIND_LABELS: Record<string, string> = {
  price: "Price change",
  percentage: "Percentage change",
  duration: "Duration / limit",
  date: "Date change",
  negation: "Meaning reversed",
  obligation: "Obligation change",
  availability: "Availability change",
  removed: "Removed clause",
  number: "Number change",
  title: "Title edit",
  edited: "Text edit",
  added: "Added text",
};

const STATE_BADGES: Record<LinkPreviewData["state"], { label: string; className: string }> = {
  pending: { label: "Snapshot pending", className: "rcpt-pill rcpt-pill-pending" },
  unchanged: { label: "Unchanged", className: "rcpt-pill rcpt-pill-unchanged" },
  changed: { label: "Changed", className: "rcpt-pill rcpt-pill-changed" },
  dead: { label: "Page unreachable", className: "rcpt-pill rcpt-pill-dead" },
  blocked: { label: "Blocked", className: "rcpt-pill rcpt-pill-blocked" },
  snapshot_skipped: { label: "Snapshot skipped", className: "rcpt-pill rcpt-pill-skipped" },
};

function formatTimestampWithZone(iso: string | null): string {
  if (!iso) {
    return "an earlier check";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return new Intl.DateTimeFormat("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "short",
  }).format(date);
}

interface PreviewPageProps {
  code: string;
}

export function PreviewPage({ code }: PreviewPageProps) {
  const [data, setData] = useState<LinkPreviewData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [reportedIds, setReportedIds] = useState<Record<number, "submitting" | "done" | "error">>({});

  // Always mark preview pages noindex.
  useEffect(() => {
    let meta = document.querySelector<HTMLMetaElement>('meta[name="robots"]');
    const created = !meta;
    if (!meta) {
      meta = document.createElement("meta");
      meta.name = "robots";
      document.head.appendChild(meta);
    }
    const prevContent = meta.content;
    meta.content = "noindex, nofollow";
    return () => {
      if (created && meta && meta.parentNode) {
        meta.parentNode.removeChild(meta);
      } else if (meta) {
        meta.content = prevContent;
      }
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    fetch(`${API_BASE_URL.replace(/\/$/, "")}/api/links/${encodeURIComponent(code)}`)
      .then(async (res) => {
        if (!res.ok) {
          const body = (await res.json().catch(() => ({}))) as { detail?: string };
          throw new Error(body.detail ?? `Could not load receipt (HTTP ${res.status}).`);
        }
        return (await res.json()) as LinkPreviewData;
      })
      .then((payload) => {
        if (!cancelled) {
          setData(payload);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load receipt.");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [code]);

  async function reportNotRealChange(changeId: number) {
    setReportedIds((prev) => ({ ...prev, [changeId]: "submitting" }));
    try {
      const res = await fetch(
        `${API_BASE_URL.replace(/\/$/, "")}/api/links/${encodeURIComponent(code)}/report`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: "not_a_real_change", change_id: changeId }),
        },
      );
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      setReportedIds((prev) => ({ ...prev, [changeId]: "done" }));
    } catch {
      setReportedIds((prev) => ({ ...prev, [changeId]: "error" }));
    }
  }

  return (
    <main className="rcpt-container">
      <header className="rcpt-header">
        <a href="/" className="rcpt-brand">
          Receipts
        </a>
        {data && (
          <span className={STATE_BADGES[data.state].className}>
            {STATE_BADGES[data.state].label}
          </span>
        )}
      </header>

      {loading && <section className="rcpt-card">Loading receipt…</section>}

      {error && (
        <section className="rcpt-card" role="alert">
          <h1 className="rcpt-title">Receipt unavailable</h1>
          <p className="rcpt-meta">{error}</p>
        </section>
      )}

      {data && (
        <>
          <section className="rcpt-card" aria-label="Link summary">
            <h1 className="rcpt-title">{data.title ?? data.target_url}</h1>
            <p className="rcpt-url">{data.target_url}</p>
            <p className="rcpt-meta">
              Link created: {formatTimestampWithZone(data.created_at)}
            </p>
            {data.first_seen_at && (
              <p className="rcpt-meta">
                First snapshot: we saw this page on {formatTimestampWithZone(data.first_seen_at)}
              </p>
            )}
            {data.last_checked_at && data.last_checked_at !== data.first_seen_at && (
              <p className="rcpt-meta">
                Latest snapshot: we saw this page on {formatTimestampWithZone(data.last_checked_at)}
              </p>
            )}

            {data.state === "pending" && (
              <p className="rcpt-meta">
                We have queued the first snapshot and have not seen this page yet. Check back shortly.
              </p>
            )}

            {data.state === "unchanged" && (
              <p className="rcpt-meta">
                We saw no confirmed changes since the first snapshot.
              </p>
            )}

            {data.state === "dead" && (
              <p className="rcpt-meta">
                We could not reach this page across multiple checks spread over 24 hours.
              </p>
            )}

            {data.state === "blocked" && (
              <p className="rcpt-meta" role="alert">
                This short link has been blocked and will not redirect.
              </p>
            )}

            {data.state === "snapshot_skipped" && (
              <div className="rcpt-excerpt-box rcpt-excerpt-before" role="status">
                <strong>Snapshot skipped:</strong>{" "}
                {data.snapshot_skip_reason ?? "Receipts did not fetch or snapshot this link."}
              </div>
            )}

            {data.state !== "blocked" && (
              <div className="rcpt-actions">
                <a
                  href={data.target_url}
                  rel="noopener noreferrer"
                  className="rcpt-btn rcpt-btn-primary"
                >
                  Continue to page
                </a>
              </div>
            )}
          </section>

          {data.risk && (
            <section className="rcpt-card" aria-label="Automated risk check">
              <div className="rcpt-header" style={{ marginBottom: "0.4rem" }}>
                <span
                  className={
                    data.risk.level === "high"
                      ? "rcpt-pill rcpt-pill-blocked"
                      : data.risk.level === "caution"
                        ? "rcpt-pill rcpt-pill-changed"
                        : "rcpt-pill rcpt-pill-pending"
                  }
                >
                  Risk: {data.risk.level}
                </span>
                <span className="rcpt-meta">
                  Checked {formatTimestampWithZone(data.risk.checked_at)}
                </span>
              </div>
              <ul style={{ margin: "0.25rem 0 0", paddingLeft: "1.25rem", fontSize: "0.88rem" }}>
                {data.risk.reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            </section>
          )}

          {data.changes.length > 0 && (
            <section aria-label="Confirmed changes">
              <h2 className="rcpt-title" style={{ marginTop: "1rem" }}>
                Confirmed changes ({data.changes.length})
              </h2>

              {data.changes.map((change) => {
                const diff = computeWordDiff(change.before_excerpt, change.after_excerpt);
                const label = KIND_LABELS[change.kind] ?? change.kind;
                const fromTs = formatTimestampWithZone(change.from_fetched_at);
                const toTs = formatTimestampWithZone(change.to_fetched_at);
                const reportState = reportedIds[change.id];

                return (
                  <article key={change.id} className="rcpt-card">
                    <div className="rcpt-header" style={{ marginBottom: "0.4rem" }}>
                      <span className="rcpt-pill rcpt-pill-changed">{label}</span>
                      <span className="rcpt-meta">Importance: {change.importance}</span>
                    </div>

                    {diff.before.length > 0 && (
                      <div className="rcpt-excerpt-box rcpt-excerpt-before">
                        <div className="rcpt-meta">We saw on {fromTs}</div>
                        <div>
                          {diff.before.map((seg, idx) =>
                            seg.changed ? (
                              <mark key={idx} className="rcpt-mark-del">
                                {seg.text}
                              </mark>
                            ) : (
                              <span key={idx}>{seg.text}</span>
                            ),
                          )}
                        </div>
                      </div>
                    )}

                    {diff.after.length > 0 ? (
                      <div className="rcpt-excerpt-box rcpt-excerpt-after">
                        <div className="rcpt-meta">We saw on {toTs}</div>
                        <div>
                          {diff.after.map((seg, idx) =>
                            seg.changed ? (
                              <mark key={idx} className="rcpt-mark-ins">
                                {seg.text}
                              </mark>
                            ) : (
                              <span key={idx}>{seg.text}</span>
                            ),
                          )}
                        </div>
                      </div>
                    ) : (
                      <div className="rcpt-excerpt-box rcpt-excerpt-after">
                        <div className="rcpt-meta">We saw on {toTs}</div>
                        <em>This clause was no longer present on the page.</em>
                      </div>
                    )}

                    <div className="rcpt-actions">
                      <button
                        type="button"
                        className="rcpt-btn"
                        onClick={() =>
                          downloadChangeCard(
                            {
                              code: data.code,
                              targetUrl: data.target_url,
                              kindLabel: label,
                              beforeText: change.before_excerpt,
                              afterText: change.after_excerpt,
                              fromTimestamp: fromTs,
                              toTimestamp: toTs,
                            },
                            change.id,
                          )
                        }
                      >
                        Download change card
                      </button>

                      <button
                        type="button"
                        className="rcpt-btn"
                        disabled={reportState === "submitting" || reportState === "done"}
                        onClick={() => reportNotRealChange(change.id)}
                      >
                        {reportState === "done"
                          ? "Reported as not a real change"
                          : reportState === "submitting"
                            ? "Reporting…"
                            : "Not a real change"}
                      </button>
                    </div>
                    {reportState === "error" && (
                      <p className="rcpt-meta" role="alert">
                        Could not submit report. Please try again.
                      </p>
                    )}
                  </article>
                );
              })}
            </section>
          )}
        </>
      )}

      <footer className="rcpt-footer">
        Snapshots record what our server saw at the times shown above. Pages can differ by place,
        device, or visitor.
      </footer>
    </main>
  );
}
