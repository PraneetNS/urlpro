import { useEffect, useState } from "react";
import { API_BASE_URL, linkApi } from "./api";
import { downloadChangeCard } from "./changeCard";
import { computeWordDiff } from "./diffHighlight";
import { describeEdit, formatTimestampWithZone } from "./format";
import { ReceiptHeader } from "./ui";

export interface ChangeItem {
  id: number;
  kind: string;
  before_excerpt: string | null;
  after_excerpt: string | null;
  importance: string;
  from_fetched_at: string | null;
  to_fetched_at: string | null;
  notice_worthy: boolean;
  earlier_destination?: boolean;
  destination_url?: string | null;
}

export interface RiskSummary {
  level: "low" | "caution" | "high";
  reasons: string[];
  checked_at: string;
}

export interface LinkPreviewData {
  code: string;
  target_url: string | null;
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
  availability: "open" | "disabled" | "scheduled" | "expired" | "exhausted";
  gate_type: "password" | "code" | null;
  destination_hidden: boolean;
  continue_url: string | null;
  redirect_type: number;
  starts_at: string | null;
  expires_at: string | null;
  max_clicks: number | null;
  edits: { old_url: string | null; new_url: string | null; edited_at: string }[];
  has_routing: boolean;
  routes: {
    when: string;
    url: string;
    risk_level: string | null;
    risk_reasons: string[];
    last_checked_at: string | null;
  }[];
}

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

/** Plain-language rules a visitor should know before opening the link. */
function describeRules(data: LinkPreviewData): string[] {
  const rules: string[] = [];
  if (data.availability === "disabled") {
    rules.push("The owner has disabled this link.");
  }
  if (data.availability === "scheduled") {
    rules.push(`This link starts working on ${formatTimestampWithZone(data.starts_at)}.`);
  }
  if (data.expires_at) {
    const verb = data.availability === "expired" ? "expired" : "expires";
    rules.push(`This link ${verb} on ${formatTimestampWithZone(data.expires_at)}.`);
  }
  if (data.availability === "exhausted") {
    rules.push(`This link has reached its limit of ${data.max_clicks} clicks.`);
  } else if (data.max_clicks) {
    rules.push(`This link stops working after ${data.max_clicks} clicks.`);
  }
  if (data.gate_type) {
    rules.push(
      data.gate_type === "password"
        ? "This link needs a password."
        : "This link needs a one-time code.",
    );
  }
  if (data.has_routing) {
    rules.push("This link sends some visitors to a different page.");
  }
  if (data.redirect_type === 301) {
    rules.push("This is a permanent redirect, so browsers may skip later warnings.");
  }
  return rules;
}

interface PreviewPageProps {
  code: string;
}

export function PreviewPage({ code }: PreviewPageProps) {
  const [data, setData] = useState<LinkPreviewData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [reportedIds, setReportedIds] = useState<Record<number, "submitting" | "done" | "error">>({});
  const [watchEmail, setWatchEmail] = useState("");
  const [watchStatus, setWatchStatus] = useState<string | null>(null);
  const [watchError, setWatchError] = useState<string | null>(null);
  const [watching, setWatching] = useState(false);

  async function handleWatchSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setWatchStatus(null);
    setWatchError(null);
    const trimmed = watchEmail.trim();
    if (!trimmed) {
      setWatchError("Enter an email address.");
      return;
    }
    setWatching(true);
    try {
      const res = await fetch(`${API_BASE_URL}/api/links/${encodeURIComponent(code)}/watch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: trimmed }),
      });
      const body = (await res.json().catch(() => ({}))) as { message?: string; detail?: string };
      if (!res.ok) {
        setWatchError(body.detail ?? `Watch request failed (HTTP ${res.status}).`);
        return;
      }
      setWatchStatus(body.message ?? "Check your inbox to confirm email alerts.");
      setWatchEmail("");
    } catch {
      setWatchError("Could not reach the ShortTrace API.");
    } finally {
      setWatching(false);
    }
  }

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

    fetch(`${API_BASE_URL}${linkApi(code)}`)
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
        `${API_BASE_URL}${linkApi(code, "/report")}`,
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
      <ReceiptHeader
        brand="ShortTrace"
        right={
          data && (
            <span className={STATE_BADGES[data.state].className}>
              {STATE_BADGES[data.state].label}
            </span>
          )
        }
      />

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
            <h1 className="rcpt-title">{data.title ?? data.target_url ?? `/${data.code}`}</h1>
            {data.destination_hidden ? (
              <p className="rcpt-meta">The owner hides the destination until the link opens.</p>
            ) : (
              <p className="rcpt-url">{data.target_url}</p>
            )}
            {describeRules(data).map((rule) => (
              <p key={rule} className="rcpt-meta">
                {rule}
              </p>
            ))}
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
                {data.snapshot_skip_reason ?? "ShortTrace did not fetch or snapshot this link."}
              </div>
            )}

            {data.continue_url && (
              <div className="rcpt-actions">
                <a
                  href={data.continue_url}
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

          {data.routes.length > 0 && (
            <section className="rcpt-card" aria-label="Other destinations">
              <h2 className="rcpt-title">Where some visitors go instead</h2>
              {data.routes.map((route, index) => (
                <div key={index}>
                  <p className="rcpt-meta">
                    {route.when} · Risk: {route.risk_level ?? "not checked yet"}
                    {route.last_checked_at &&
                      ` · Checked ${formatTimestampWithZone(route.last_checked_at)}`}
                  </p>
                  <p className="rcpt-url">{route.url}</p>
                  {route.risk_level !== "low" && route.risk_reasons.length > 0 && (
                    <ul className="rcpt-codes">
                      {route.risk_reasons.map((reason) => (
                        <li key={reason}>{reason}</li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </section>
          )}

          {data.edits.length > 0 && (
            <section className="rcpt-card" aria-label="Destination history">
              <h2 className="rcpt-title">The owner changed where this link goes</h2>
              {data.edits.map((edit, index) => (
                <div key={index}>
                  <p className="rcpt-meta">{formatTimestampWithZone(edit.edited_at)}</p>
                  {(edit.old_url || edit.new_url) && (
                    <p className="rcpt-url">{describeEdit(edit)}</p>
                  )}
                </div>
              ))}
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
                    {change.destination_url && (
                      <p className="rcpt-url">Seen on {change.destination_url}</p>
                    )}
                    {change.earlier_destination && (
                      <p className="rcpt-meta">Seen on an earlier destination of this link.</p>
                    )}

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
                              targetUrl: change.earlier_destination
                                ? "an earlier destination of this link"
                                : (change.destination_url ?? data.target_url ?? ""),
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

          {data.status === "active" && !data.destination_hidden && (
            <section className="rcpt-card rcpt-form" aria-label="Watch this link">
              <div className="rcpt-header rcpt-tight">
                <h2 className="rcpt-title" style={{ margin: 0 }}>
                  Watch this link
                </h2>
                <a
                  href={`${API_BASE_URL}/api/links/${encodeURIComponent(data.code)}/feed.atom`}
                  className="rcpt-btn"
                >
                  Atom feed
                </a>
              </div>
              <form onSubmit={handleWatchSubmit} className="rcpt-form">
                <label htmlFor="watch-email">
                  Email alerts (confirm by email, one-click unsubscribe)
                  <input
                    id="watch-email"
                    type="email"
                    required
                    placeholder="you@example.com"
                    value={watchEmail}
                    onChange={(e) => setWatchEmail(e.target.value)}
                    disabled={watching}
                    className="rcpt-input"
                  />
                </label>
                <button type="submit" disabled={watching} className="rcpt-btn">
                  {watching ? "Subscribing…" : "Watch by email"}
                </button>
              </form>
              {watchStatus && (
                <p role="status" className="rcpt-saved">
                  {watchStatus}
                </p>
              )}
              {watchError && (
                <p role="alert" className="rcpt-error">
                  {watchError}
                </p>
              )}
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
