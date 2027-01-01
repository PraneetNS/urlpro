import { useMemo, useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { KNOWN_TRACKING_PARAMS } from "./linkCleaner";

const SENSITIVE_PARAM_NAMES = new Set([
  "token",
  "access_token",
  "id_token",
  "refresh_token",
  "auth_token",
  "session",
  "session_id",
  "sessionid",
  "sid",
  "key",
  "api_key",
  "apikey",
  "secret",
  "client_secret",
  "password",
  "passwd",
  "pwd",
  "auth",
  "sig",
  "signature",
  "jwt",
  "bearer",
  "reset_token",
  "magic_token",
  "invite_token",
]);

const REDIRECT_PARAM_NAMES = new Set(["url", "u", "q", "next", "to", "target", "redirect", "dest", "continue"]);

const IPV4_RE = /^(\d{1,3}\.){3}\d{1,3}$/;

interface ParamAnalysis {
  key: string;
  value: string;
  kind: "tracking" | "sensitive" | "redirect" | "ordinary";
  note: string;
}

interface XrayReport {
  protocol: string;
  protocolNote: string;
  host: string;
  registrableDomain: string;
  subdomains: string;
  port: string;
  hasCredentials: boolean;
  isPunycode: boolean;
  isIpLiteral: boolean;
  path: string;
  pathSegments: string[];
  pathNote: string;
  params: ParamAnalysis[];
  hash: string;
  observations: string[];
}

function splitDomain(hostname: string): { registrable: string; subdomains: string } {
  const clean = hostname.toLowerCase().replace(/\.$/, "");
  if (!clean || IPV4_RE.test(clean) || clean.startsWith("[")) {
    return { registrable: clean, subdomains: "" };
  }
  const parts = clean.split(".").filter(Boolean);
  if (parts.length <= 2) {
    return { registrable: clean, subdomains: "" };
  }
  const tail2 = parts.slice(-2).join(".");
  const multiTld = new Set(["co.uk", "co.in", "com.au", "org.uk", "co.jp", "com.br"]);
  const take = multiTld.has(tail2) && parts.length >= 3 ? 3 : 2;
  return {
    registrable: parts.slice(-take).join("."),
    subdomains: parts.slice(0, -take).join("."),
  };
}

function analyzeUrl(raw: string): { report: XrayReport | null; error: string | null } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { report: null, error: null };
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { report: null, error: "Enter a full URL starting with https:// or http://." };
  }

  const host = parsed.hostname;
  const isPunycode = host.toLowerCase().split(".").some((label) => label.startsWith("xn--"));
  const isIpLiteral = IPV4_RE.test(host) || host.startsWith("[");
  const hasCredentials = Boolean(parsed.username || parsed.password);
  const { registrable, subdomains } = splitDomain(host);
  const defaultPort = parsed.protocol === "https:" ? "443" : parsed.protocol === "http:" ? "80" : "";
  const port = parsed.port || defaultPort || "(none)";

  const pathSegments = parsed.pathname
    .split("/")
    .filter(Boolean)
    .map((seg) => {
      try {
        return decodeURIComponent(seg);
      } catch {
        return seg;
      }
    });

  const lowerPath = parsed.pathname.toLowerCase();
  const looksLikeBounce =
    lowerPath.includes("/redirect") || lowerPath.includes("/out") || lowerPath === "/url";
  const pathNote = looksLikeBounce
    ? "Path resembles a bounce or redirect handler."
    : pathSegments.length === 0
      ? "Root path (/)."
      : `${pathSegments.length} path ${pathSegments.length === 1 ? "segment" : "segments"}.`;

  const params: ParamAnalysis[] = [];
  for (const [key, value] of parsed.searchParams.entries()) {
    const lk = key.toLowerCase();
    if (SENSITIVE_PARAM_NAMES.has(lk) || /^(ghp_|sk-|eyj)/i.test(value)) {
      params.push({
        key,
        value,
        kind: "sensitive",
        note: "Looks like a token, key, or credential. Avoid sharing publicly.",
      });
    } else if (KNOWN_TRACKING_PARAMS.has(lk)) {
      params.push({
        key,
        value,
        kind: "tracking",
        note: "Known campaign or click-tracking parameter.",
      });
    } else if (REDIRECT_PARAM_NAMES.has(lk) && /^(https?:)?\/\//i.test(value.trim())) {
      params.push({
        key,
        value,
        kind: "redirect",
        note: "Contains another URL; may bounce visitors to a different host.",
      });
    } else {
      params.push({
        key,
        value,
        kind: "ordinary",
        note: "Application parameter.",
      });
    }
  }

  const observations: string[] = [];
  if (parsed.protocol === "http:") {
    observations.push("Uses unencrypted HTTP instead of HTTPS.");
  } else if (parsed.protocol !== "https:") {
    observations.push(`Non-web scheme (${parsed.protocol}) — inspect carefully before opening.`);
  }
  if (hasCredentials) {
    observations.push("Contains embedded username/password before '@' (often used to disguise the real host).");
  }
  if (isPunycode) {
    observations.push("Hostname contains Punycode (xn--) internationalized labels.");
  }
  if (isIpLiteral) {
    observations.push("Destination is a raw IP address rather than a domain name.");
  }
  if (parsed.port && parsed.port !== "80" && parsed.port !== "443") {
    observations.push(`Uses non-standard port ${parsed.port}.`);
  }
  if (subdomains && subdomains.split(".").length >= 2) {
    observations.push(`Deep subdomain prefix ('${subdomains}') — the actual domain is '${registrable}'.`);
  }
  if (params.some((p) => p.kind === "sensitive")) {
    observations.push("Contains parameters that look like tokens or secrets.");
  }
  if (params.some((p) => p.kind === "redirect")) {
    observations.push("Contains a nested redirect URL parameter.");
  }
  if (observations.length === 0) {
    observations.push(
      "No local URL syntax anomalies found. Static parsing alone cannot verify the destination page.",
    );
  }

  const protocolNote =
    parsed.protocol === "https:"
      ? "Encrypted HTTPS web scheme."
      : parsed.protocol === "http:"
        ? "Unencrypted HTTP web scheme."
        : "Non-HTTP scheme.";

  return {
    report: {
      protocol: parsed.protocol,
      protocolNote,
      host,
      registrableDomain: registrable,
      subdomains,
      port,
      hasCredentials,
      isPunycode,
      isIpLiteral,
      path: parsed.pathname || "/",
      pathSegments,
      pathNote,
      params,
      hash: parsed.hash,
      observations,
    },
    error: null,
  };
}

export default function XrayPage() {
  const [input, setInput] = useState("");
  const { report, error } = useMemo(() => analyzeUrl(input), [input]);

  return (
    <main className="rcpt-container">
      <ReceiptHeader
        brand="ShortTrace"
        right={
          <a href="/" className="rcpt-btn">
            Home
          </a>
        }
      />

      <div className="rcpt-card rcpt-form">
        <div className="rcpt-header rcpt-tight">
          <Stamp tone="solid">LINK X-RAY</Stamp>
          <span className="rcpt-meta">100% LOCAL · OFFLINE</span>
        </div>
        <h1 className="rcpt-title">Inspect a URL locally</h1>
        <p className="rcpt-prose">
          Paste any URL to break down its host, path, and parameters inside your browser. Nothing is
          fetched or sent to any server.
        </p>
        <label htmlFor="xray-url">
          URL to inspect
          <input
            id="xray-url"
            type="text"
            className="rcpt-input"
            placeholder="https://sub.example.com/path?utm_source=news&id=42#top"
            value={input}
            onChange={(e) => setInput(e.target.value)}
          />
        </label>
        <div className="rcpt-actions" style={{ marginTop: 0 }}>
          <button
            type="button"
            className="rcpt-btn"
            onClick={() =>
              setInput(
                "https://login.billing.example.com/redirect?to=https://other.test&utm_source=mail&token=abc123#step2",
              )
            }
          >
            Load sample URL
          </button>
          {input && (
            <button type="button" className="rcpt-btn" onClick={() => setInput("")}>
              Clear
            </button>
          )}
        </div>
      </div>

      {error && (
        <div role="alert" className="rcpt-error">
          {error}
        </div>
      )}

      {report && (
        <section aria-label="X-ray breakdown" className="rcpt-card rcpt-form">
          <div className="rcpt-header rcpt-tight">
            <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
              Local breakdown
            </h2>
            <Stamp tone="tinted">STATIC PARSE</Stamp>
          </div>

          <div className="rcpt-row">
            <div className="rcpt-meta">HOST &amp; DOMAIN</div>
            <p className="rcpt-url" style={{ marginBottom: "0.25rem" }}>
              <strong>{report.host || "(none)"}</strong> (port {report.port})
            </p>
            <p className="rcpt-meta" style={{ margin: 0 }}>
              Actual domain: <code>{report.registrableDomain || "(none)"}</code>
              {report.subdomains ? (
                <>
                  {" "}
                  · Subdomain: <code>{report.subdomains}</code>
                </>
              ) : null}
            </p>
          </div>

          <div className="rcpt-row">
            <div className="rcpt-meta">SCHEME</div>
            <p className="rcpt-prose">
              <code>{report.protocol}</code> — {report.protocolNote}
            </p>
          </div>

          <div className="rcpt-row">
            <div className="rcpt-meta">PATH</div>
            <p className="rcpt-url" style={{ marginBottom: "0.25rem" }}>
              {report.path}
            </p>
            <p className="rcpt-meta" style={{ margin: 0 }}>
              {report.pathNote}
            </p>
            {report.pathSegments.length > 0 && (
              <ul className="rcpt-codes">
                {report.pathSegments.map((seg, idx) => (
                  <li key={`${idx}-${seg}`}>
                    [{idx + 1}] {seg}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="rcpt-row">
            <div className="rcpt-meta">QUERY PARAMETERS ({report.params.length})</div>
            {report.params.length === 0 ? (
              <p className="rcpt-prose">No query parameters.</p>
            ) : (
              <ul className="rcpt-ranking" style={{ marginTop: "0.4rem" }}>
                {report.params.map((p, idx) => (
                  <li
                    key={`${idx}-${p.key}`}
                    style={{ display: "grid", gridTemplateColumns: "1fr", gap: "0.2rem" }}
                  >
                    <div className="rcpt-header rcpt-tight" style={{ marginBottom: 0 }}>
                      <code>
                        {p.key}={p.value}
                      </code>
                      <Stamp tone={p.kind === "sensitive" || p.kind === "redirect" ? "solid" : "dashed"}>
                        {p.kind.toUpperCase()}
                      </Stamp>
                    </div>
                    <span className="rcpt-meta" style={{ margin: 0 }}>
                      {p.note}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {report.hash && (
            <div className="rcpt-row">
              <div className="rcpt-meta">FRAGMENT (BROWSER-ONLY)</div>
              <p className="rcpt-prose">
                <code>{report.hash}</code> — stays in the browser and is not sent in HTTP requests.
              </p>
            </div>
          )}

          <div className="rcpt-row">
            <div className="rcpt-meta">OBSERVATIONS</div>
            <ul className="rcpt-codes">
              {report.observations.map((obs) => (
                <li key={obs}>{obs}</li>
              ))}
            </ul>
          </div>
        </section>
      )}

      <footer className="rcpt-footer">
        Parsed locally in your browser. Zero network requests made.
      </footer>
    </main>
  );
}
