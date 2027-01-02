import { useState } from "react";
import { linkPage } from "../api";
import { formatDisplayUrl } from "../urlDisplay";
import {
  clearReceiptDrawer,
  type DrawerReceipt,
  totalCharsSaved,
} from "./receiptDrawerStorage";

export default function ReceiptDrawer({
  items,
  onCleared,
}: {
  items: DrawerReceipt[];
  onCleared: () => void;
}) {
  const [copiedCode, setCopiedCode] = useState<string | null>(null);
  const totalSaved = totalCharsSaved(items);

  async function copyUrl(code: string, shortUrl: string) {
    try {
      await navigator.clipboard.writeText(shortUrl);
      setCopiedCode(code);
    } catch {
      setCopiedCode(null);
    }
  }

  function handleExport() {
    const payload = JSON.stringify(
      {
        exported_at: new Date().toISOString(),
        total_links: items.length,
        total_chars_saved: totalSaved,
        receipts: items,
      },
      null,
      2,
    );
    const blob = new Blob([payload], { type: "application/json" });
    const href = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = href;
    a.download = "shorttrace-receipts.json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(href);
  }

  function handleClear() {
    clearReceiptDrawer();
    onCleared();
  }

  return (
    <section aria-label="Receipt drawer" className="rcpt-card rcpt-form">
      <div className="rcpt-header rcpt-tight">
        <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
          Receipt drawer
        </h2>
        <span className="rcpt-pill rcpt-stamp-tinted">
          {items.length} {items.length === 1 ? "link" : "links"} · {totalSaved} chars saved
        </span>
      </div>
      <p className="rcpt-meta" style={{ margin: 0 }}>
        Stored only in this browser. Owner tokens are never saved here.
      </p>

      {items.length === 0 ? (
        <p className="rcpt-prose">No recent links saved yet.</p>
      ) : (
        <ul className="rcpt-ranking" style={{ gap: "0.75rem" }}>
          {items.map((item) => (
            <li
              key={item.code}
              className="rcpt-row"
              style={{ display: "grid", gridTemplateColumns: "1fr", gap: "0.3rem" }}
            >
              <div className="rcpt-header rcpt-tight" style={{ marginBottom: 0 }}>
                <a
                  href={item.short_url}
                  rel="noreferrer"
                  className="rcpt-mono"
                  style={{ fontWeight: 700, wordBreak: "break-all" }}
                >
                  {formatDisplayUrl(item.short_url)}
                </a>
                <span className="rcpt-meta">
                  {item.chars_saved > 0 ? `-${item.chars_saved} chars` : "not shorter"}
                </span>
              </div>
              <div className="rcpt-meta" style={{ wordBreak: "break-all", margin: 0 }}>
                {item.target_url}
              </div>
              <div className="rcpt-actions" style={{ marginTop: "0.25rem" }}>
                <button
                  type="button"
                  className="rcpt-btn"
                  onClick={() => copyUrl(item.code, item.short_url)}
                >
                  {copiedCode === item.code ? "Copied" : "Copy"}
                </button>
                <a href={linkPage("receipt", item.code, item.domain)} className="rcpt-btn">
                  Receipt
                </a>
                <a
                  href={`/tools/qr-studio#url=${encodeURIComponent(item.short_url)}`}
                  className="rcpt-btn"
                >
                  QR card
                </a>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div className="rcpt-actions">
        <button
          type="button"
          className="rcpt-btn"
          onClick={handleExport}
          disabled={items.length === 0}
        >
          Export JSON
        </button>
        <button
          type="button"
          className="rcpt-btn rcpt-btn-danger"
          onClick={handleClear}
          disabled={items.length === 0}
        >
          Clear drawer
        </button>
      </div>
    </section>
  );
}
