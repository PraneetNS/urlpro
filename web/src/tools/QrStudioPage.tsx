import QRCode from "qrcode";
import { useEffect, useRef, useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { formatDisplayUrl } from "../urlDisplay";

const INK = "#14213D";
const PAPER = "#F5F0E6";

function initialUrlFromQuery(): string {
  // After "#", so that the address is not sent to the server.
  const param = new URLSearchParams(window.location.hash.slice(1)).get("url")?.trim();
  return param || "https://shorttrace.example/Ab3xZ";
}

function wrapText(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  maxLines: number,
): string[] {
  const lines: string[] = [];
  let current = "";
  for (const ch of text) {
    const next = current + ch;
    if (ctx.measureText(next).width > maxWidth && current.length > 0) {
      lines.push(current);
      current = ch;
      if (lines.length === maxLines - 1) break;
    } else {
      current = next;
    }
  }
  if (current) lines.push(current);
  return lines.slice(0, maxLines);
}

export default function QrStudioPage() {
  const [url, setUrl] = useState<string>(() => initialUrlFromQuery());
  const [label, setLabel] = useState("SCAN RECEIPT");
  const [note, setNote] = useState("Records what our server saw at share time.");
  const [darkCard, setDarkCard] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const trimmed = url.trim();
    if (!trimmed) {
      setError("Enter a URL to generate a QR receipt card.");
      return;
    }

    let qr: ReturnType<typeof QRCode.create>;
    try {
      qr = QRCode.create(trimmed, { errorCorrectionLevel: "M" });
      setError(null);
    } catch {
      setError("Could not encode this URL into a QR code.");
      return;
    }

    const w = 640;
    const h = 860;
    canvas.width = w;
    canvas.height = h;

    const bg = darkCard ? INK : PAPER;
    const fg = darkCard ? PAPER : INK;

    // Outer paper/ink fill
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    // Outer dashed border
    ctx.strokeStyle = fg;
    ctx.lineWidth = 3;
    ctx.setLineDash([8, 6]);
    ctx.strokeRect(20, 20, w - 40, h - 56);
    ctx.setLineDash([]);

    // Header bar
    ctx.fillStyle = fg;
    ctx.font = "800 32px ui-monospace, Menlo, Consolas, monospace";
    ctx.fillText("SHORTTRACE", 44, 78);

    // Stamp box
    const stampText = (label.trim() || "QR RECEIPT").toUpperCase().slice(0, 18);
    ctx.font = "700 20px ui-monospace, Menlo, Consolas, monospace";
    const stampW = ctx.measureText(stampText).width + 28;
    ctx.fillStyle = fg;
    ctx.fillRect(w - 44 - stampW, 46, stampW, 38);
    ctx.fillStyle = bg;
    ctx.fillText(stampText, w - 44 - stampW + 14, 72);

    // Dashed rule
    ctx.strokeStyle = fg;
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 6]);
    ctx.beginPath();
    ctx.moveTo(44, 102);
    ctx.lineTo(w - 44, 102);
    ctx.stroke();
    ctx.setLineDash([]);

    // QR code ALWAYS sits on a bright PAPER (#F5F0E6) quiet zone with INK (#14213D) modules
    // so it scans reliably in both light and dark card themes.
    const qrBoxSize = 440;
    const qrBoxX = Math.floor((w - qrBoxSize) / 2);
    const qrBoxY = 136;
    ctx.fillStyle = PAPER;
    ctx.fillRect(qrBoxX, qrBoxY, qrBoxSize, qrBoxSize);
    ctx.strokeStyle = fg;
    ctx.lineWidth = 2;
    ctx.strokeRect(qrBoxX, qrBoxY, qrBoxSize, qrBoxSize);

    const modules = qr.modules;
    const count = modules.size;
    const quiet = 28;
    const cell = Math.floor((qrBoxSize - quiet * 2) / count);
    const actualSize = cell * count;
    const startX = qrBoxX + Math.floor((qrBoxSize - actualSize) / 2);
    const startY = qrBoxY + Math.floor((qrBoxSize - actualSize) / 2);

    ctx.fillStyle = INK;
    for (let r = 0; r < count; r++) {
      for (let c = 0; c < count; c++) {
        if (modules.get(r, c)) {
          ctx.fillRect(startX + c * cell, startY + r * cell, cell, cell);
        }
      }
    }

    // Clean display URL (without https:// or www.)
    const displayUrl = formatDisplayUrl(trimmed);
    ctx.fillStyle = fg;
    ctx.font = "700 26px ui-monospace, Menlo, Consolas, monospace";
    const urlLines = wrapText(ctx, displayUrl, w - 88, 2);
    urlLines.forEach((line, i) => {
      ctx.fillText(line, 44, 628 + i * 34);
    });

    // Note
    ctx.font = "400 20px system-ui, -apple-system, sans-serif";
    const noteLines = wrapText(ctx, note.trim() || "Generated locally in ShortTrace.", w - 88, 2);
    noteLines.forEach((line, i) => {
      ctx.fillText(line, 44, 718 + i * 28);
    });

    // Serrated torn bottom edge
    ctx.fillStyle = fg;
    const toothW = 24;
    const toothH = 14;
    ctx.beginPath();
    ctx.moveTo(0, h);
    for (let x = 0; x < w; x += toothW) {
      ctx.lineTo(x + toothW / 2, h - toothH);
      ctx.lineTo(x + toothW, h);
    }
    ctx.closePath();
    ctx.fill();
  }, [url, label, note, darkCard]);

  function handleDownload() {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dataUrl = canvas.toDataURL("image/png");
    const a = document.createElement("a");
    a.href = dataUrl;
    a.download = "shorttrace-qr-receipt.png";
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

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
          <Stamp tone="solid">QR RECEIPT STUDIO</Stamp>
          <span className="rcpt-meta">100% LOCAL · CANVAS PNG</span>
        </div>
        <h1 className="rcpt-title">Generate a QR receipt card</h1>
        <p className="rcpt-prose">
          Rendered on a local canvas with full <code>https://</code> encoded in the QR code and a
          clean display link underneath. Works offline.
        </p>

        <label htmlFor="qr-url">
          Link URL (full https:// encoded in QR)
          <input
            id="qr-url"
            type="url"
            className="rcpt-input"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
        </label>

        <label htmlFor="qr-label">
          Stamp label
          <input
            id="qr-label"
            type="text"
            maxLength={18}
            className="rcpt-input"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
          />
        </label>

        <label htmlFor="qr-note">
          Footer note
          <input
            id="qr-note"
            type="text"
            maxLength={90}
            className="rcpt-input"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </label>

        <label className="rcpt-choice">
          <input
            type="checkbox"
            checked={darkCard}
            onChange={(e) => setDarkCard(e.target.checked)}
          />
          <span>Dark ink card (keeps bright paper quiet zone around QR)</span>
        </label>
      </div>

      {error && (
        <div role="alert" className="rcpt-error">
          {error}
        </div>
      )}

      <section aria-label="QR receipt preview" className="rcpt-card rcpt-form">
        <canvas
          ref={canvasRef}
          aria-label="QR receipt card canvas"
          style={{ width: "100%", height: "auto", display: "block", border: "1px solid var(--ink-30)" }}
        />
        <button
          type="button"
          className="rcpt-btn rcpt-btn-primary"
          onClick={handleDownload}
          disabled={Boolean(error) || !url.trim()}
        >
          Download QR receipt PNG
        </button>
      </section>

      <footer className="rcpt-footer">
        Rendered locally on HTML canvas. Zero network requests made.
      </footer>
    </main>
  );
}
