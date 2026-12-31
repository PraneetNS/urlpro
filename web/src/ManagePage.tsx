import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, API_BASE_URL, ApiError, errorMessage, linkApi, linkPage, recallOwnerToken, rememberOwnerToken } from "./api";
import { describeEdit, formatTimestampWithZone, toLocalInput } from "./format";
import { type Routing, RoutingForm } from "./RoutingForm";

export interface ManagedLink extends Routing {
  code: string;
  short_url: string;
  target_url: string;
  status: string;
  availability: "open" | "disabled" | "scheduled" | "expired" | "exhausted";
  redirect_type: number;
  starts_at: string | null;
  expires_at: string | null;
  max_clicks: number | null;
  click_count: number;
  gate_type: "password" | "code" | null;
  unused_gate_codes: number;
  claimed: boolean;
  card_title: string | null;
  card_description: string | null;
  edits: { old_url: string | null; new_url: string | null; edited_at: string }[];
  warnings: string[];
}

const AVAILABILITY_LABELS: Record<ManagedLink["availability"], string> = {
  open: "Working",
  disabled: "Disabled",
  scheduled: "Not started",
  expired: "Expired",
  exhausted: "Click cap reached",
};

const fromLocalInput = (value: string) => (value ? new Date(value).toISOString() : null);

export function ManagePage({ code }: { code: string }) {
  const [token, setToken] = useState<string | null>(() => recallOwnerToken(code));
  const [link, setLink] = useState<ManagedLink | null>(null);
  const [needsToken, setNeedsToken] = useState(false);
  const [signedIn, setSignedIn] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [newCodes, setNewCodes] = useState<string[]>([]);
  const path = (suffix = "") => linkApi(code, suffix);

  const load = useCallback(
    async (ownerToken: string | null) => {
      setError(null);
      try {
        setLink(await api<ManagedLink>(linkApi(code, "/manage"), { ownerToken }));
        setNeedsToken(false);
        if (ownerToken) {
          rememberOwnerToken(code, ownerToken);
        }
      } catch (err) {
        const refused = err instanceof ApiError && (err.status === 401 || err.status === 403);
        setNeedsToken(refused);
        if (!refused || ownerToken) {
          setError(errorMessage(err));
        }
      }
    },
    [code],
  );

  useEffect(() => {
    void load(recallOwnerToken(code));
    api("/api/auth/me").then(
      () => setSignedIn(true),
      () => setSignedIn(false),
    );
  }, [code, load]);

  /** Run one owner action. Returns whether it worked. */
  async function run(action: () => Promise<ManagedLink>, message: string): Promise<boolean> {
    setError(null);
    setSaved(null);
    try {
      const updated = await action();
      setLink(updated);
      setSaved([message, ...updated.warnings].join(" "));
      return true;
    } catch (err) {
      setError(errorMessage(err));
      return false;
    }
  }

  const patch = (body: Record<string, unknown>, message: string) =>
    run(() => api<ManagedLink>(path(), { method: "PATCH", body, ownerToken: token }), message);

  const toggle = (action: "disable" | "enable") =>
    run(
      () => api<ManagedLink>(path(`/${action}`), { method: "POST", ownerToken: token }),
      action === "disable" ? "Link disabled." : "Link enabled.",
    );

  const claim = () =>
    run(async () => {
      await api(path("/claim"), { method: "POST", body: { owner_token: token } });
      return api<ManagedLink>(path("/manage"), { ownerToken: token });
    }, "This link is now in your account.");

  async function createCodes(count: number) {
    setError(null);
    try {
      const result = await api<{ codes: string[] }>(path("/gate-codes"), {
        method: "POST",
        body: { count },
        ownerToken: token,
      });
      setNewCodes(result.codes);
      setLink(await api<ManagedLink>(path("/manage"), { ownerToken: token }));
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <main className="rcpt-container">
      <header className="rcpt-header">
        <a href="/" className="rcpt-brand">
          ShortTrace
        </a>
        <a href="/account" className="rcpt-btn">
          Account
        </a>
      </header>

      {!link && !needsToken && !error && <section className="rcpt-card">Loading…</section>}
      {needsToken && (
        <TokenForm
          code={code}
          onSubmit={(value) => {
            setToken(value);
            void load(value);
          }}
        />
      )}
      {error && (
        <p role="alert" className="rcpt-error">
          {error}
        </p>
      )}
      {saved && (
        <p role="status" className="rcpt-saved">
          {saved}
        </p>
      )}

      {link && (
        <>
          <section className="rcpt-card" aria-label="Link status">
            <div className="rcpt-header rcpt-tight">
              <h1 className="rcpt-title">{link.short_url}</h1>
              <span
                className={`rcpt-pill ${
                  link.availability === "open" && link.status !== "blocked"
                    ? "rcpt-pill-unchanged"
                    : "rcpt-pill-dead"
                }`}
              >
                {link.status === "blocked"
                  ? "Blocked by an administrator"
                  : AVAILABILITY_LABELS[link.availability]}
              </span>
            </div>
            <div className="rcpt-actions">
              {link.availability === "disabled" ? (
                <button type="button" className="rcpt-btn" onClick={() => toggle("enable")}>
                  Enable link
                </button>
              ) : (
                <button
                  type="button"
                  className="rcpt-btn rcpt-btn-danger"
                  onClick={() => toggle("disable")}
                >
                  Disable link now
                </button>
              )}
              <a href={linkPage("receipt", link.code)} className="rcpt-btn">
                View receipt
              </a>
              <a href={linkPage("stats", link.code)} className="rcpt-btn">
                Clicks
              </a>
              {signedIn && token && !link.claimed && (
                <button type="button" className="rcpt-btn" onClick={claim}>
                  Add to my account
                </button>
              )}
            </div>
          </section>

          <DestinationForm
            key={link.target_url}
            link={link}
            onSave={(url) => patch({ target_url: url }, "Destination changed.")}
          />
          <RulesForm
            key={[link.redirect_type, link.starts_at, link.expires_at, link.max_clicks].join()}
            link={link}
            onSave={(body) => patch(body, "Rules saved.")}
          />
          <RoutingForm
            key={JSON.stringify([link.rules, link.variants])}
            routing={link}
            defaultUrl={link.target_url}
            onSave={(body) =>
              run(
                () =>
                  api<ManagedLink>(path("/rules"), { method: "PUT", body, ownerToken: token }),
                "Routing saved.",
              )
            }
          />
          <GateForm
            key={link.gate_type ?? "none"}
            link={link}
            newCodes={newCodes}
            onSave={async (gate) => {
              if (await patch({ gate }, "Access saved.")) {
                setNewCodes([]);
              }
            }}
            onCreateCodes={createCodes}
          />

          <CardForm
            key={`${link.card_title}|${link.card_description}`}
            link={link}
            onSave={(body) => patch(body, "Preview card saved.")}
          />

          {link.redirect_type === 302 && link.status !== "blocked" && (
            <section className="rcpt-card" aria-label="QR code">
              <h2 className="rcpt-title">QR code</h2>
              <img
                className="rcpt-qr"
                src={`${API_BASE_URL}${path("/qr.svg")}`}
                alt={`QR code for ${link.short_url}`}
              />
              <p className="rcpt-meta">
                Scans are counted separately. You can change the destination after printing.
              </p>
              <a className="rcpt-btn" href={`${API_BASE_URL}${path("/qr.svg")}`} download={`${link.code}.svg`}>
                Download SVG
              </a>
            </section>
          )}

          {link.edits.length > 0 && (
            <section className="rcpt-card" aria-label="Destination history">
              <h2 className="rcpt-title">Destination history</h2>
              {link.edits.map((edit, index) => (
                <div key={index}>
                  <p className="rcpt-meta">{formatTimestampWithZone(edit.edited_at)}</p>
                  <p className="rcpt-url">{describeEdit(edit)}</p>
                </div>
              ))}
            </section>
          )}
        </>
      )}
    </main>
  );
}

function TokenForm({ code, onSubmit }: { code: string; onSubmit: (token: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <form
      className="rcpt-card rcpt-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(value.trim());
      }}
    >
      <h1 className="rcpt-title">Manage /{code}</h1>
      <p className="rcpt-meta">
        Enter the owner token you got when you created this link, or{" "}
        <a href="/account">sign in</a> if it is in your account.
      </p>
      <label>
        Owner token
        <input
          className="rcpt-input"
          type="password"
          autoComplete="off"
          required
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      </label>
      <button type="submit" className="rcpt-btn rcpt-btn-primary">
        Continue
      </button>
    </form>
  );
}

function DestinationForm({
  link,
  onSave,
}: {
  link: ManagedLink;
  onSave: (url: string) => Promise<boolean>;
}) {
  const [url, setUrl] = useState(link.target_url);
  return (
    <form
      className="rcpt-card rcpt-form"
      onSubmit={(e) => {
        e.preventDefault();
        void onSave(url.trim());
      }}
    >
      <h2 className="rcpt-title">Destination</h2>
      <label>
        Destination URL
        <input
          className="rcpt-input"
          type="url"
          required
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
      </label>
      <p className="rcpt-meta">
        Every change is shown on the public receipt, and we check the new page from scratch.
      </p>
      <button type="submit" className="rcpt-btn" disabled={url.trim() === link.target_url}>
        Change destination
      </button>
    </form>
  );
}

function RulesForm({
  link,
  onSave,
}: {
  link: ManagedLink;
  onSave: (body: Record<string, unknown>) => Promise<boolean>;
}) {
  const initial = {
    redirect_type: String(link.redirect_type),
    starts_at: toLocalInput(link.starts_at),
    expires_at: toLocalInput(link.expires_at),
    max_clicks: link.max_clicks === null ? "" : String(link.max_clicks),
  };
  const [values, setValues] = useState(initial);
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const set = (name: keyof typeof initial) => (e: { target: { value: string } }) =>
    setValues((prev) => ({ ...prev, [name]: e.target.value }));

  function submit(event: FormEvent) {
    event.preventDefault();
    // Send only what changed, so an expiry already in the past does not block other edits.
    const body: Record<string, unknown> = {};
    if (values.redirect_type !== initial.redirect_type) {
      body.redirect_type = Number(values.redirect_type);
    }
    if (values.starts_at !== initial.starts_at) {
      body.starts_at = fromLocalInput(values.starts_at);
    }
    if (values.expires_at !== initial.expires_at) {
      body.expires_at = fromLocalInput(values.expires_at);
    }
    if (values.max_clicks !== initial.max_clicks) {
      body.max_clicks = values.max_clicks ? Number(values.max_clicks) : null;
    }
    void onSave(body);
  }

  return (
    <form className="rcpt-card rcpt-form" onSubmit={submit}>
      <h2 className="rcpt-title">Rules</h2>
      <label>
        Starts ({zone})
        <input
          className="rcpt-input"
          type="datetime-local"
          value={values.starts_at}
          onChange={set("starts_at")}
        />
      </label>
      <label>
        Expires ({zone})
        <input
          className="rcpt-input"
          type="datetime-local"
          value={values.expires_at}
          onChange={set("expires_at")}
        />
      </label>
      <label>
        Click cap
        <input
          className="rcpt-input"
          type="number"
          min={1}
          step={1}
          placeholder="No limit"
          value={values.max_clicks}
          onChange={set("max_clicks")}
        />
      </label>
      {link.max_clicks !== null && (
        <p className="rcpt-meta">
          {link.click_count} of {link.max_clicks} clicks used. Previews and known bots do not count.
        </p>
      )}
      <label>
        Redirect type
        <select
          className="rcpt-input"
          value={values.redirect_type}
          onChange={set("redirect_type")}
        >
          <option value="302">302, temporary (recommended)</option>
          <option value="301">301, permanent</option>
        </select>
      </label>
      {values.redirect_type === "301" && (
        <p className="rcpt-meta">
          Browsers may remember a 301 and skip later warnings, edits and disabling. It only works
          without rules, access limits or destination edits.
        </p>
      )}
      <button
        type="submit"
        className="rcpt-btn"
        disabled={JSON.stringify(values) === JSON.stringify(initial)}
      >
        Save rules
      </button>
    </form>
  );
}

function CardForm({
  link,
  onSave,
}: {
  link: ManagedLink;
  onSave: (body: Record<string, unknown>) => Promise<boolean>;
}) {
  const [title, setTitle] = useState(link.card_title ?? "");
  const [description, setDescription] = useState(link.card_description ?? "");
  return (
    <form
      className="rcpt-card rcpt-form"
      onSubmit={(e) => {
        e.preventDefault();
        void onSave({
          card_title: title.trim() || null,
          card_description: description.trim() || null,
        });
      }}
    >
      <h2 className="rcpt-title">Preview card</h2>
      <p className="rcpt-meta">
        What chat apps show when someone shares this link. Leave the title empty to use the
        page&apos;s own card. The site it opens is always named.
      </p>
      <label>
        Card title
        <input
          className="rcpt-input"
          maxLength={120}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
        />
      </label>
      <label>
        Card text
        <input
          className="rcpt-input"
          maxLength={300}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
      </label>
      <button type="submit" className="rcpt-btn">
        Save card
      </button>
    </form>
  );
}

function GateForm({
  link,
  newCodes,
  onSave,
  onCreateCodes,
}: {
  link: ManagedLink;
  newCodes: string[];
  onSave: (gate: { type: string; password?: string } | null) => Promise<void>;
  onCreateCodes: (count: number) => Promise<void>;
}) {
  const [type, setType] = useState<string>(link.gate_type ?? "none");
  const [password, setPassword] = useState("");
  const [count, setCount] = useState("1");
  const unchanged = type === (link.gate_type ?? "none") && type !== "password";

  return (
    <section className="rcpt-card" aria-label="Access">
      <form
        className="rcpt-form"
        onSubmit={(e) => {
          e.preventDefault();
          const gate = type === "none" ? null : type === "code" ? { type } : { type, password };
          void onSave(gate);
          setPassword("");
        }}
      >
        <h2 className="rcpt-title">Access</h2>
        <label>
          Who can open this link
          <select className="rcpt-input" value={type} onChange={(e) => setType(e.target.value)}>
            <option value="none">Anyone with the link</option>
            <option value="password">Anyone with the password</option>
            <option value="code">Anyone with a one-time code</option>
          </select>
        </label>
        {type === "password" && (
          <label>
            {link.gate_type === "password" ? "New link password" : "Link password"}
            <input
              className="rcpt-input"
              type="password"
              autoComplete="new-password"
              minLength={8}
              maxLength={256}
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
        )}
        {type !== "none" && (
          <p className="rcpt-meta">The public receipt hides the destination while this is on.</p>
        )}
        <button type="submit" className="rcpt-btn" disabled={unchanged}>
          Save access
        </button>
      </form>

      {link.gate_type === "code" && (
        <form
          className="rcpt-form"
          onSubmit={(e) => {
            e.preventDefault();
            void onCreateCodes(Number(count));
          }}
        >
          <p className="rcpt-meta">{link.unused_gate_codes} unused codes.</p>
          <label>
            How many new codes
            <input
              className="rcpt-input"
              type="number"
              min={1}
              max={50}
              required
              value={count}
              onChange={(e) => setCount(e.target.value)}
            />
          </label>
          <button type="submit" className="rcpt-btn">
            Create codes
          </button>
          {newCodes.length > 0 && (
            <div role="status">
              <p className="rcpt-meta">
                Send one code to each person. They are shown only this once.
              </p>
              <ul className="rcpt-codes">
                {newCodes.map((value) => (
                  <li key={value}>
                    <code>{value}</code>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </form>
      )}
    </section>
  );
}
