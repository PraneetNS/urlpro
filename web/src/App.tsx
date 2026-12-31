import { FormEvent, useState } from "react";
import { AccountPage } from "./AccountPage";
import { AdminPage } from "./AdminPage";
import { API_BASE_URL, rememberOwnerToken } from "./api";
import { ManagePage } from "./ManagePage";
import { PreviewPage } from "./PreviewPage";
import { PrivacyPage } from "./PrivacyPage";
import { StatsPage } from "./StatsPage";

interface CreatedLink {
  code: string;
  short_url: string;
  target_url: string;
  owner_token: string;
  claimed?: boolean;
  snapshot_skipped?: boolean;
  warnings?: string[];
}

function parsePreviewCode(pathname: string): string | null {
  const match = /^\/([A-Za-z0-9_-]+)\+$/.exec(pathname);
  return match ? match[1] : null;
}

export function App() {
  const path = window.location.pathname;
  if (path === "/admin" || path === "/admin/") {
    return <AdminPage />;
  }
  if (path === "/privacy" || path === "/privacy/" || path === "/removal" || path === "/removal/") {
    return <PrivacyPage />;
  }
  if (path === "/account" || path === "/account/") {
    return <AccountPage />;
  }
  const manageMatch = /^\/manage\/([A-Za-z0-9_-]+)\/?$/.exec(path);
  if (manageMatch) {
    return <ManagePage code={manageMatch[1]} />;
  }
  const statsMatch = /^\/stats\/([A-Za-z0-9_-]+)\/?$/.exec(path);
  if (statsMatch) {
    return <StatsPage code={statsMatch[1]} />;
  }
  const previewCode = parsePreviewCode(path);
  if (previewCode) {
    return <PreviewPage code={previewCode} />;
  }
  return <CreateLinkPage />;
}

function CreateLinkPage() {
  const [url, setUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CreatedLink | null>(null);
  const [copiedField, setCopiedField] = useState<"url" | "token" | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setResult(null);
    setCopiedField(null);

    const trimmed = url.trim();
    if (!trimmed) {
      setError("Please enter a URL.");
      return;
    }

    setSubmitting(true);
    try {
      const response = await fetch(`${API_BASE_URL}/api/links`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ url: trimmed }),
      });

      const data = (await response.json()) as CreatedLink & { detail?: string };
      if (!response.ok) {
        setError(data.detail ?? `Request failed with status ${response.status}.`);
        return;
      }

      rememberOwnerToken(data.code, data.owner_token);
      setResult(data);
    } catch {
      setError("Could not reach the Receipts API. Please try again.");
    } finally {
      setSubmitting(false);
    }
  }

  async function copyText(text: string, field: "url" | "token") {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedField(field);
    } catch {
      setCopiedField(null);
    }
  }

  return (
    <main className="rcpt-container">
      <header style={{ marginBottom: "1.5rem" }}>
        <div className="rcpt-header rcpt-tight">
          <h1 style={{ margin: 0 }}>Receipts</h1>
          <a href="/account" className="rcpt-btn">
            Account
          </a>
        </div>
        <p style={{ marginTop: 0, color: "#475569" }}>
          A free short link that remembers what a page said when it was shared, and shows what changed since.
        </p>
      </header>

      <form onSubmit={handleSubmit} className="rcpt-card" style={{ display: "grid", gap: "0.75rem" }}>
        <label htmlFor="target-url" style={{ fontWeight: 600 }}>
          Destination URL
        </label>
        <input
          id="target-url"
          name="url"
          type="url"
          required
          placeholder="https://example.com/article"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          disabled={submitting}
          style={{
            padding: "0.65rem 0.75rem",
            fontSize: "1rem",
            borderRadius: "6px",
            border: "1px solid #cbd5e1",
            width: "100%",
          }}
        />
        <button type="submit" disabled={submitting} className="rcpt-btn rcpt-btn-primary">
          {submitting ? "Creating…" : "Create short link"}
        </button>
      </form>

      {error && (
        <div
          role="alert"
          className="rcpt-excerpt-box rcpt-excerpt-before"
          style={{ color: "#991b1b" }}
        >
          {error}
        </div>
      )}

      {result && (
        <section aria-label="Created short link" className="rcpt-card" style={{ display: "grid", gap: "0.75rem" }}>
          <div>
            <div className="rcpt-meta">Short link</div>
            <div className="rcpt-actions" style={{ marginTop: "0.25rem", alignItems: "center" }}>
              <a href={result.short_url} rel="noreferrer" style={{ wordBreak: "break-all", fontWeight: 600 }}>
                {result.short_url}
              </a>
              <button type="button" className="rcpt-btn" onClick={() => copyText(result.short_url, "url")}>
                {copiedField === "url" ? "Copied" : "Copy link"}
              </button>
              <a href={`/${result.code}+`} className="rcpt-btn">
                View receipt (/{result.code}+)
              </a>
              <a href={`/manage/${result.code}`} className="rcpt-btn">
                Manage link
              </a>
            </div>
          </div>

          <div>
            <div className="rcpt-meta">One-time owner token</div>
            <div className="rcpt-actions" style={{ marginTop: "0.25rem", alignItems: "center" }}>
              <code style={{ wordBreak: "break-all", background: "#f1f5f9", padding: "0.2rem 0.4rem" }}>
                {result.owner_token}
              </code>
              <button type="button" className="rcpt-btn" onClick={() => copyText(result.owner_token, "token")}>
                {copiedField === "token" ? "Copied" : "Copy token"}
              </button>
            </div>
            <p className="rcpt-meta" style={{ color: "#92400e", marginTop: "0.35rem" }}>
              Save this owner token now. It is shown only once.{" "}
              {result.claimed
                ? "This link is in your account, so the token is only a backup."
                : "You need it to change, disable or claim this link."}
            </p>
          </div>

          {result.warnings && result.warnings.length > 0 && (
            <div
              role="status"
              style={{
                padding: "0.65rem 0.85rem",
                borderRadius: "6px",
                backgroundColor: "#fffbeb",
                border: "1px solid #fde68a",
                color: "#92400e",
                fontSize: "0.9rem",
              }}
            >
              {result.warnings.map((warning) => (
                <div key={warning}>{warning}</div>
              ))}
            </div>
          )}
        </section>
      )}

      <footer className="rcpt-footer">
        Snapshots record what our server saw at a given time.{" "}
        <a href="/privacy">Privacy &amp; removal contact</a>
      </footer>
    </main>
  );
}
