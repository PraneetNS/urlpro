import { type FormEvent, useEffect, useRef, useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { CompareResult } from "./CompareResult";
import { cleanTrackingParams, isSensitiveParam } from "./linkCleaner";
import {
  bookmarklet,
  highlightUrl,
  isWebAddress,
  LONG_LINK,
  MAX_NOTE,
  MAX_QUOTE,
  MAX_TITLE,
  packReceipt,
  type PocketReceipt,
  readDraft,
  receiptCode,
  unpackReceipt,
} from "./pocketReceipt";
import { useTextCompare } from "./useTextCompare";

const PATH = "/tools/pocket";

function hasSecret(url: string): boolean {
  if (!isWebAddress(url)) return false;
  return [...new URL(url).searchParams].some(([key, value]) => isSensitiveParam(key, value));
}

const utc = (iso: string) => `${new Date(iso).toISOString().slice(0, 16).replace("T", " ")} UTC`;

function Header() {
  return (
    <ReceiptHeader
      right={
        <a href="/" className="rcpt-btn">
          Home
        </a>
      }
    />
  );
}

function BookmarkButton() {
  const ref = useRef<HTMLAnchorElement>(null);
  // React refuses to render javascript: links, and a bookmark button has to be one.
  useEffect(() => {
    ref.current?.setAttribute("href", bookmarklet(window.location.origin));
  }, []);
  return (
    <section className="rcpt-card rcpt-form">
      <h2 className="rcpt-section-h2">One-click button</h2>
      <p className="rcpt-prose">
        On a computer, drag this to your bookmarks bar. Then select text on any page, even one you
        are signed in to, and click it. Some sites block bookmark buttons. Copy and paste instead.
      </p>
      <div className="rcpt-actions">
        <a ref={ref} className="rcpt-btn" onClick={(event) => event.preventDefault()}>
          Pocket receipt
        </a>
      </div>
    </section>
  );
}

function MakeReceipt({ draft }: { draft: ReturnType<typeof readDraft> }) {
  const [url, setUrl] = useState(draft ? (cleanTrackingParams(draft.url)?.cleanedUrl ?? draft.url) : "");
  const [title, setTitle] = useState(draft?.title ?? "");
  const [quote, setQuote] = useState(draft?.quote ?? "");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [link, setLink] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  async function make(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setLink(null);
    setCopied(false);
    const address = url.trim();
    if (!isWebAddress(address) || address.length > 2000) {
      setError("Enter the full page address, starting with https:// or http://.");
      return;
    }
    if (!quote.trim()) {
      setError("Paste what the page says.");
      return;
    }
    const receipt: PocketReceipt = {
      url: address,
      title: title.trim(),
      quote: quote.trim(),
      note: note.trim(),
      savedAt: new Date().toISOString(),
    };
    setLink(`${window.location.origin}${PATH}#${await packReceipt(receipt)}`);
  }

  async function copy() {
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link);
      setCopied(true);
    } catch {
      setError("The link could not be copied. Select it and copy it yourself.");
    }
  }

  return (
    <>
      <form className="rcpt-card rcpt-form" onSubmit={make} noValidate>
        <div className="rcpt-header rcpt-tight">
          <Stamp tone="solid">POCKET RECEIPT</Stamp>
          <span className="rcpt-meta">NOTHING IS SENT TO US</span>
        </div>
        <h1 className="rcpt-title">Put what a page says inside a link</h1>
        <p className="rcpt-prose">
          For pages our server cannot see, such as an order, a booking or a chat with support. The
          text is packed into the link itself. We never receive it, so only people with the link can
          read it, and we cannot recover it if the link is lost.
        </p>
        <label>
          Page address
          <input
            type="url"
            className="rcpt-input"
            placeholder="https://shop.example/orders/42"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
        </label>
        {hasSecret(url) && (
          <div role="status" className="rcpt-notice-box">
            This address seems to contain a password or sign-in key. Everyone with the link would see
            it. Remove that part first.
          </div>
        )}
        <label>
          What the page says ({quote.length} of {MAX_QUOTE} characters)
          <textarea
            rows={6}
            className="rcpt-input"
            maxLength={MAX_QUOTE}
            placeholder="Free returns within 30 days of delivery."
            value={quote}
            onChange={(e) => setQuote(e.target.value)}
          />
        </label>
        <label>
          Page name (optional)
          <input
            className="rcpt-input"
            maxLength={MAX_TITLE}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <label>
          Note (optional)
          <input
            className="rcpt-input"
            maxLength={MAX_NOTE}
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </label>
        {error && (
          <div role="alert" className="rcpt-error">
            {error}
          </div>
        )}
        <button type="submit" className="rcpt-btn rcpt-btn-primary">
          Make the link
        </button>
      </form>

      {link && (
        <section aria-label="Your pocket receipt" className="rcpt-card rcpt-form rcpt-print-in">
          <h2 className="rcpt-section-h2">Your link</h2>
          <textarea
            aria-label="Link"
            readOnly
            rows={3}
            className="rcpt-input"
            value={link}
            onFocus={(e) => e.target.select()}
          />
          {link.length > LONG_LINK && (
            <div role="status" className="rcpt-notice-box">
              This link has {link.length} characters. Some apps cut off long links, so test it, or
              quote less.
            </div>
          )}
          <div className="rcpt-actions">
            <button type="button" className="rcpt-btn rcpt-btn-primary" onClick={copy}>
              {copied ? "Copied" : "Copy link"}
            </button>
            <a href={link} target="_blank" rel="noopener" className="rcpt-btn">
              Open it
            </a>
          </div>
        </section>
      )}
      <BookmarkButton />
    </>
  );
}

function ShowReceipt({ receipt }: { receipt: PocketReceipt }) {
  const [now, setNow] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const state = useTextCompare(now.trim() ? receipt.quote : "", now.trim());

  useEffect(() => {
    void receiptCode(receipt).then(setCode);
  }, [receipt]);

  return (
    <>
      <article className="rcpt-card rcpt-form">
        <div className="rcpt-header rcpt-tight">
          <Stamp tone="solid">POCKET RECEIPT</Stamp>
          <span className="rcpt-meta">{utc(receipt.savedAt)}</span>
        </div>
        <div role="note" className="rcpt-notice-box">
          Written by whoever made this link. ShortTrace has not checked it, so it proves nothing by
          itself.
        </div>
        <h1 className="rcpt-title">{receipt.title || new URL(receipt.url).hostname}</h1>
        <p className="rcpt-url">{receipt.url}</p>
        <blockquote className="rcpt-excerpt-box rcpt-excerpt-before rcpt-quote">
          {receipt.quote}
        </blockquote>
        {receipt.note && <p className="rcpt-prose">Note: {receipt.note}</p>}
        <div className="rcpt-actions">
          <a
            href={highlightUrl(receipt.url, receipt.quote)}
            target="_blank"
            rel="noopener noreferrer nofollow"
            className="rcpt-btn rcpt-btn-primary"
          >
            Open {new URL(receipt.url).hostname}
          </a>
          <a href={PATH} className="rcpt-btn">
            Make your own
          </a>
        </div>
        <p className="rcpt-meta">
          Most browsers highlight the quoted words if the page still has them.
        </p>
        {code && (
          <p className="rcpt-meta">
            Check code <code>{code}</code>. It changes if anything in the receipt is edited, so two
            people can compare codes.
          </p>
        )}
      </article>

      <section className="rcpt-card rcpt-form">
        <h2 className="rcpt-section-h2">What does the page say now?</h2>
        <label>
          Paste the same part of the page today
          <textarea
            rows={5}
            className="rcpt-input"
            value={now}
            onChange={(e) => setNow(e.target.value)}
          />
        </label>
      </section>
      {now.trim() && <CompareResult state={state} />}
    </>
  );
}

type View =
  | { kind: "loading" }
  | { kind: "make"; draft: ReturnType<typeof readDraft> }
  | { kind: "show"; receipt: PocketReceipt }
  | { kind: "damaged" };

export default function PocketPage() {
  const [view, setView] = useState<View>({ kind: "loading" });

  useEffect(() => {
    let current = 0;
    function read() {
      const turn = ++current;
      const hash = window.location.hash.slice(1);
      if (hash.startsWith("draft=")) {
        setView({ kind: "make", draft: readDraft(hash.slice(6)) });
        // Keeps the selected text out of the browser history.
        window.history.replaceState(null, "", PATH);
      } else if (hash) {
        void unpackReceipt(hash).then((receipt) => {
          if (turn === current) setView(receipt ? { kind: "show", receipt } : { kind: "damaged" });
        });
      } else {
        setView({ kind: "make", draft: null });
      }
    }
    read();
    window.addEventListener("hashchange", read);
    return () => {
      current = -1;
      window.removeEventListener("hashchange", read);
    };
  }, []);

  return (
    <main className="rcpt-container">
      <Header />
      {view.kind === "make" && <MakeReceipt draft={view.draft} />}
      {view.kind === "show" && <ShowReceipt key={window.location.hash} receipt={view.receipt} />}
      {view.kind === "damaged" && (
        <div role="alert" className="rcpt-error">
          This pocket receipt is damaged or incomplete. Some apps cut off long links, so ask for it
          again in another way. <a href={PATH}>Make your own</a>
        </div>
      )}
      <footer className="rcpt-footer">
        This page cannot contact any server, ours included. Your browser enforces that.
      </footer>
    </main>
  );
}
