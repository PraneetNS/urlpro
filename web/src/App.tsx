import { FormEvent, lazy, Suspense, useEffect, useMemo, useState } from "react";
import { AccountPage } from "./AccountPage";
import { AdminPage } from "./AdminPage";
import { api, API_BASE_URL, linkPage, rememberOwnerToken } from "./api";
import { DeveloperPage } from "./DeveloperPage";
import { ManagePage } from "./ManagePage";
import { PagesPage } from "./PagesPage";
import { PreviewPage } from "./PreviewPage";
import { PrivacyPage } from "./PrivacyPage";
import { ResetPage } from "./ResetPage";
import { StatsPage } from "./StatsPage";
import { TermsPage } from "./TermsPage";
import { cleanTrackingParams } from "./tools/linkCleaner";
import {
  addToReceiptDrawer,
  type DrawerReceipt,
  loadReceiptDrawer,
  totalCharsSaved,
} from "./tools/receiptDrawerStorage";
import { ReceiptHeader } from "./ui";
import { describeLengthComparison, formatDisplayUrl } from "./urlDisplay";

const XrayPage = lazy(() => import("./tools/XrayPage"));
const PocketPage = lazy(() => import("./tools/PocketPage"));
const ComparePage = lazy(() => import("./tools/ComparePage"));
const StealthEditPage = lazy(() => import("./tools/StealthEditPage"));
const QrStudioPage = lazy(() => import("./tools/QrStudioPage"));
const ReceiptDrawer = lazy(() => import("./tools/ReceiptDrawer"));

interface CreatedLink {
  code: string;
  short_url: string;
  target_url: string;
  owner_token: string;
  claimed?: boolean;
  domain?: string | null;
  snapshot_skipped?: boolean;
  warnings?: string[];
}

interface UrlCheckResult {
  url: string;
  final_url: string;
  level: "low" | "caution" | "high";
  reasons: string[];
  rdap_status: "ok" | "unknown";
  fetched: boolean;
  warnings: string[];
}

function extractSharedUrl(search: string): string | null {
  const params = new URLSearchParams(search);
  const direct = params.get("url")?.trim();
  if (direct && /^https?:\/\//i.test(direct)) {
    return direct;
  }
  const text = params.get("text")?.trim() ?? "";
  const match = /https?:\/\/[^\s<>"]+/.exec(text);
  return match ? match[0] : null;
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
  if (path === "/terms" || path === "/terms/") {
    return <TermsPage />;
  }
  if (path === "/account" || path === "/account/") {
    return <AccountPage />;
  }
  if (path === "/developer" || path === "/developer/") {
    return <DeveloperPage />;
  }
  if (path === "/reset" || path === "/reset/") {
    return <ResetPage />;
  }
  if (path === "/pages" || path === "/pages/") {
    return <PagesPage />;
  }
  const toolFallback = (
    <main className="rcpt-container">
      <div className="rcpt-card">
        <p className="rcpt-meta">Loading tool…</p>
      </div>
    </main>
  );
  if (path === "/tools/xray" || path === "/tools/xray/") {
    return (
      <Suspense fallback={toolFallback}>
        <XrayPage />
      </Suspense>
    );
  }
  if (path === "/tools/pocket" || path === "/tools/pocket/") {
    return (
      <Suspense fallback={toolFallback}>
        <PocketPage />
      </Suspense>
    );
  }
  if (path === "/tools/compare" || path === "/tools/compare/") {
    return (
      <Suspense fallback={toolFallback}>
        <ComparePage />
      </Suspense>
    );
  }
  if (path === "/tools/stealth-edit" || path === "/tools/stealth-edit/") {
    return (
      <Suspense fallback={toolFallback}>
        <StealthEditPage />
      </Suspense>
    );
  }
  if (path === "/tools/qr-studio" || path === "/tools/qr-studio/") {
    return (
      <Suspense fallback={toolFallback}>
        <QrStudioPage />
      </Suspense>
    );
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
  const [sharedPrefill] = useState<string | null>(() => extractSharedUrl(window.location.search));
  const [url, setUrl] = useState(() => sharedPrefill ?? "");
  const [submitting, setSubmitting] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [domains, setDomains] = useState<string[] | null>(null);
  const [slug, setSlug] = useState("");
  const [domain, setDomain] = useState("");
  const [extraShort, setExtraShort] = useState(false);
  const [checkResult, setCheckResult] = useState<UrlCheckResult | null>(null);
  const [undoClean, setUndoClean] = useState<{
    originalUrl: string;
    removedKeys: string[];
  } | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerItems, setDrawerItems] = useState<DrawerReceipt[]>(() => loadReceiptDrawer());

  const cleanPreview = useMemo(() => cleanTrackingParams(url), [url]);

  useEffect(() => {
    if (sharedPrefill) {
      window.history.replaceState(null, "", window.location.pathname);
    }
  }, [sharedPrefill]);

  // Own link names and domains need an account. Everyone else sees the plain form.
  useEffect(() => {
    api<{ hostname: string; verified: boolean }[]>("/api/domains").then(
      (found) => setDomains(found.filter((d) => d.verified).map((d) => d.hostname)),
      () => setDomains(null),
    );
  }, []);
  const [result, setResult] = useState<CreatedLink | null>(null);
  const [copiedField, setCopiedField] = useState<"url" | "token" | null>(null);

  async function handleCheckOnly() {
    setError(null);
    setCheckResult(null);
    const trimmed = url.trim();
    if (!trimmed) {
      setError("Please enter a URL.");
      return;
    }
    setChecking(true);
    try {
      const response = await fetch(`${API_BASE_URL}/api/check`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: trimmed }),
      });
      const data = (await response.json()) as UrlCheckResult & { detail?: string };
      if (!response.ok) {
        setError(data.detail ?? `Check failed with status ${response.status}.`);
        return;
      }
      setCheckResult(data);
    } catch {
      setError("Could not reach the ShortTrace API. Please try again.");
    } finally {
      setChecking(false);
    }
  }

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
        body: JSON.stringify({
          url: trimmed,
          ...(slug.trim() && { slug: slug.trim() }),
          ...(domain && { domain }),
          ...(extraShort && !slug.trim() && { short_code_length: 4 }),
        }),
      });

      const data = (await response.json()) as CreatedLink & { detail?: string };
      if (!response.ok) {
        setError(data.detail ?? `Request failed with status ${response.status}.`);
        return;
      }

      rememberOwnerToken(data.code, data.owner_token);
      setResult({ ...data, domain: domain || null });
      setDrawerItems(
        addToReceiptDrawer({
          code: data.code,
          short_url: data.short_url,
          target_url: data.target_url,
          domain: domain || null,
        }),
      );
    } catch {
      setError("Could not reach the ShortTrace API. Please try again.");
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
      <ReceiptHeader
        brand="ShortTrace"
        asHeading
        right={
          <a href="/account" className="rcpt-btn">
            Account
          </a>
        }
      />
      <p className="rcpt-lead">
        A free short link that remembers what a page said when it was shared, and shows what changed since.
      </p>

      <form onSubmit={handleSubmit} className="rcpt-card rcpt-form">
        {sharedPrefill && (
          <div role="status" className="rcpt-notice-box">
            Shared URL pre-filled. Review it and click Create short link to confirm.
          </div>
        )}
        <label htmlFor="target-url">
          Destination URL
          <input
            id="target-url"
            name="url"
            type="url"
            required
            placeholder="https://example.com/article"
            value={url}
            onChange={(e) => {
              setUrl(e.target.value);
              setUndoClean(null);
            }}
            disabled={submitting}
            className="rcpt-input"
          />
        </label>
        {cleanPreview && cleanPreview.removed.length > 0 && (
          <div role="status" className="rcpt-notice-box" style={{ display: "grid", gap: "0.45rem" }}>
            <div>
              <strong>{cleanPreview.removed.length}</strong> known tracking{" "}
              {cleanPreview.removed.length === 1 ? "parameter" : "parameters"} found:{" "}
              <code>{cleanPreview.removed.map((p) => `${p.key}=${p.value}`).join(", ")}</code>
            </div>
            <div className="rcpt-actions" style={{ marginTop: 0 }}>
              <button
                type="button"
                className="rcpt-btn"
                onClick={() => {
                  setUndoClean({
                    originalUrl: cleanPreview.originalUrl,
                    removedKeys: cleanPreview.removed.map((p) => p.key),
                  });
                  setUrl(cleanPreview.cleanedUrl);
                }}
              >
                Remove tracking params
              </button>
            </div>
          </div>
        )}
        {undoClean && (
          <div role="status" className="rcpt-notice-box" style={{ display: "grid", gap: "0.45rem" }}>
            <div>
              Removed tracking params: <code>{undoClean.removedKeys.join(", ")}</code>
            </div>
            <div className="rcpt-actions" style={{ marginTop: 0 }}>
              <button
                type="button"
                className="rcpt-btn"
                onClick={() => {
                  setUrl(undoClean.originalUrl);
                  setUndoClean(null);
                }}
              >
                Undo clean
              </button>
            </div>
          </div>
        )}
        {!slug.trim() && (
          <label style={{ display: "flex", alignItems: "center", gap: "0.5rem", fontSize: "0.85rem" }}>
            <input
              type="checkbox"
              checked={extraShort}
              onChange={(e) => setExtraShort(e.target.checked)}
              disabled={submitting}
            />
            <span>4-character code (guessable — public links only)</span>
          </label>
        )}
        {extraShort && !slug.trim() && (
          <div role="note" className="rcpt-notice-box">
            4-character links are guessable. Do not use them for private pages.
          </div>
        )}
        {domains && (
          <details className="rcpt-form">
            <summary>Choose the link name</summary>
            <label>
              Link name (optional)
              <input
                className="rcpt-input"
                placeholder="spring-sale"
                pattern="[A-Za-z0-9][A-Za-z0-9_\-]{2,31}"
                title="3 to 32 letters, digits, hyphens or underscores"
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
              />
            </label>
            {domains.length > 0 && (
              <label>
                Domain
                <select
                  className="rcpt-input"
                  value={domain}
                  onChange={(e) => setDomain(e.target.value)}
                >
                  <option value="">ShortTrace</option>
                  {domains.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </details>
        )}
        <button type="submit" disabled={submitting || checking} className="rcpt-btn rcpt-btn-primary">
          {submitting ? "Creating…" : "Create short link"}
        </button>
        <button
          type="button"
          disabled={submitting || checking}
          onClick={handleCheckOnly}
          className="rcpt-btn"
          style={{ width: "100%" }}
        >
          {checking ? "Checking URL…" : "Check URL without shortening"}
        </button>
      </form>

      {checkResult && (
        <section aria-label="URL risk check" className="rcpt-card rcpt-form rcpt-print-in">
          <div className="rcpt-header rcpt-tight">
            <span
              className={
                checkResult.level === "high"
                  ? "rcpt-pill rcpt-pill-blocked"
                  : checkResult.level === "caution"
                    ? "rcpt-pill rcpt-pill-changed"
                    : "rcpt-pill rcpt-pill-pending"
              }
            >
              Risk: {checkResult.level}
            </span>
            <span className="rcpt-meta">
              {checkResult.fetched ? "Page inspected" : "URL-only check"}
            </span>
          </div>
          <p className="rcpt-url">{checkResult.final_url}</p>
          <ul className="rcpt-codes">
            {checkResult.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
          {checkResult.warnings.length > 0 && (
            <div role="status" className="rcpt-notice-box">
              {checkResult.warnings.map((w) => (
                <div key={w}>{w}</div>
              ))}
            </div>
          )}
        </section>
      )}

      {error && (
        <div role="alert" className="rcpt-error">
          {error}
        </div>
      )}

      {result && (() => {
        const displayShort = formatDisplayUrl(result.short_url);
        const lengthInfo = describeLengthComparison(result.target_url, result.short_url);
        return (
        <section
          key={result.code}
          aria-label="Created short link"
          className="rcpt-card rcpt-form rcpt-print-in"
        >
          <div>
            <div className="rcpt-meta">Short link</div>
            <div className="rcpt-actions">
              <a href={result.short_url} rel="noreferrer" className="rcpt-mono" style={{ wordBreak: "break-all", fontWeight: 700 }}>
                {displayShort}
              </a>
              <button type="button" className="rcpt-btn" onClick={() => copyText(result.short_url, "url")}>
                {copiedField === "url" ? "Copied" : "Copy link"}
              </button>
              <a href={linkPage("receipt", result.code, result.domain)} className="rcpt-btn">
                View receipt (/{result.code}+)
              </a>
              <a href={linkPage("manage", result.code, result.domain)} className="rcpt-btn">
                Manage link
              </a>
            </div>
            <p className="rcpt-meta" style={{ marginTop: "0.4rem" }}>
              {lengthInfo.summary}
            </p>
          </div>

          <hr className="rcpt-divider" />

          <div>
            <div className="rcpt-meta">One-time owner token</div>
            <div className="rcpt-actions">
              <code>{result.owner_token}</code>
              <button type="button" className="rcpt-btn" onClick={() => copyText(result.owner_token, "token")}>
                {copiedField === "token" ? "Copied" : "Copy token"}
              </button>
            </div>
            <p className="rcpt-meta">
              Save this owner token now. It is shown only once.{" "}
              {result.claimed
                ? "This link is in your account, so the token is only a backup."
                : "You need it to change, disable or claim this link."}
            </p>
          </div>

          {result.snapshot_skipped && (
            <p className="rcpt-meta">
              To keep what this page says, put it in a <a href="/tools/pocket">pocket receipt</a>.
              That stays in your browser.
            </p>
          )}

          {result.warnings && result.warnings.length > 0 && (
            <div role="status" className="rcpt-notice-box">
              {result.warnings.map((warning) => (
                <div key={warning}>{warning}</div>
              ))}
            </div>
          )}
        </section>
        );
      })()}

      <section aria-label="Local browser tools" className="rcpt-card rcpt-form">
        <div className="rcpt-header rcpt-tight">
          <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
            Private tools (work offline)
          </h2>
          <button
            type="button"
            className="rcpt-btn"
            aria-expanded={drawerOpen}
            onClick={() => setDrawerOpen((prev) => !prev)}
          >
            Receipt drawer ({drawerItems.length} · {totalCharsSaved(drawerItems)} saved)
          </button>
        </div>
        <p className="rcpt-meta">What you enter in these tools stays in your browser.</p>
        <div className="rcpt-actions" style={{ marginTop: 0 }}>
          <a href="/tools/pocket" className="rcpt-btn">
            Pocket receipt
          </a>
          <a href="/tools/xray" className="rcpt-btn">
            Link X-ray
          </a>
          <a href="/tools/compare" className="rcpt-btn">
            Compare text
          </a>
          <a href="/tools/stealth-edit" className="rcpt-btn">
            Stealth Edit
          </a>
          <a href="/tools/qr-studio" className="rcpt-btn">
            QR studio
          </a>
        </div>
      </section>

      {drawerOpen && (
        <Suspense
          fallback={
            <div className="rcpt-card">
              <p className="rcpt-meta">Loading drawer…</p>
            </div>
          }
        >
          <ReceiptDrawer items={drawerItems} onCleared={() => setDrawerItems([])} />
        </Suspense>
      )}

      <footer className="rcpt-footer">
        Snapshots record what our server saw at a given time.{" "}
        <a href="/privacy">Privacy &amp; removal</a> · <a href="/terms">Terms &amp; abuse</a>
      </footer>
    </main>
  );
}
