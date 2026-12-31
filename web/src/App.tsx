import { FormEvent, useState } from "react";

interface CreatedLink {
  code: string;
  short_url: string;
  target_url: string;
  owner_token: string;
  snapshot_skipped?: boolean;
  warnings?: string[];
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";

export function App() {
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
      const response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/api/links`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: trimmed }),
      });

      const data = (await response.json()) as CreatedLink & { detail?: string };
      if (!response.ok) {
        setError(data.detail ?? `Request failed with status ${response.status}.`);
        return;
      }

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
    <main
      style={{
        fontFamily: "system-ui, -apple-system, sans-serif",
        maxWidth: "36rem",
        margin: "2.5rem auto",
        padding: "0 1rem",
        lineHeight: 1.5,
      }}
    >
      <header style={{ marginBottom: "1.5rem" }}>
        <h1 style={{ marginBottom: "0.25rem" }}>Receipts</h1>
        <p style={{ marginTop: 0, color: "#444" }}>
          A free short link that remembers what a page said when it was shared, and shows what changed since.
        </p>
      </header>

      <form onSubmit={handleSubmit} style={{ display: "grid", gap: "0.75rem" }}>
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
            border: "1px solid #bbb",
            width: "100%",
            boxSizing: "border-box",
          }}
        />
        <button
          type="submit"
          disabled={submitting}
          style={{
            padding: "0.7rem 1rem",
            fontSize: "1rem",
            fontWeight: 600,
            borderRadius: "6px",
            border: "none",
            backgroundColor: "#111",
            color: "#fff",
            cursor: submitting ? "not-allowed" : "pointer",
          }}
        >
          {submitting ? "Creating…" : "Create short link"}
        </button>
      </form>

      {error && (
        <div
          role="alert"
          style={{
            marginTop: "1rem",
            padding: "0.75rem 1rem",
            borderRadius: "6px",
            backgroundColor: "#fef2f2",
            border: "1px solid #fecaca",
            color: "#991b1b",
          }}
        >
          {error}
        </div>
      )}

      {result && (
        <section
          aria-label="Created short link"
          style={{
            marginTop: "1.5rem",
            padding: "1rem",
            borderRadius: "8px",
            border: "1px solid #ddd",
            backgroundColor: "#fafafa",
            display: "grid",
            gap: "0.75rem",
          }}
        >
          <div>
            <div style={{ fontSize: "0.85rem", color: "#555" }}>Short link</div>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
              <a href={result.short_url} rel="noreferrer" style={{ wordBreak: "break-all", fontWeight: 600 }}>
                {result.short_url}
              </a>
              <button type="button" onClick={() => copyText(result.short_url, "url")}>
                {copiedField === "url" ? "Copied" : "Copy link"}
              </button>
            </div>
          </div>

          <div>
            <div style={{ fontSize: "0.85rem", color: "#555" }}>One-time owner token</div>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
              <code style={{ wordBreak: "break-all", background: "#eee", padding: "0.2rem 0.4rem" }}>
                {result.owner_token}
              </code>
              <button type="button" onClick={() => copyText(result.owner_token, "token")}>
                {copiedField === "token" ? "Copied" : "Copy token"}
              </button>
            </div>
            <p style={{ margin: "0.35rem 0 0", fontSize: "0.85rem", color: "#92400e" }}>
              Save this owner token now. It is shown only once and is required to delete this link.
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

      <footer style={{ marginTop: "2rem", color: "#666", fontSize: "0.85rem" }}>
        Snapshots record what our server saw at a given time.
      </footer>
    </main>
  );
}
