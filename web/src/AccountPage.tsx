import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError, errorMessage, linkPage } from "./api";
import { parseCode } from "./format";

interface OwnedLink {
  code: string;
  domain: string | null;
  short_url: string;
  target_url: string;
  status: string;
  disabled: boolean;
}

export function AccountPage() {
  const [email, setEmail] = useState<string | null>(null);
  const [links, setLinks] = useState<OwnedLink[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [deleted, setDeleted] = useState(false);

  const load = useCallback(async () => {
    try {
      const me = await api<{ email: string }>("/api/auth/me");
      setLinks(await api<OwnedLink[]>("/api/auth/links"));
      setEmail(me.email);
    } catch (err) {
      setEmail(null);
      if (!(err instanceof ApiError && err.status === 401)) {
        setError(errorMessage(err));
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function signOut() {
    setError(null);
    try {
      await api("/api/auth/logout", { method: "POST" });
      setEmail(null);
      setLinks([]);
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
        {email && (
          <button type="button" className="rcpt-btn" onClick={signOut}>
            Sign out
          </button>
        )}
      </header>

      {loading && <section className="rcpt-card">Loading…</section>}
      {error && (
        <p role="alert" className="rcpt-error">
          {error}
        </p>
      )}

      {deleted && (
        <p role="status" className="rcpt-saved">
          Your account has been deleted.
        </p>
      )}
      {!loading && !email && !deleted && <SignInForm onSignedIn={load} />}
      {email && (
        <>
          <p className="rcpt-meta">
            Signed in as {email} · <a href="/pages">Link pages</a> ·{" "}
            <a href="/developer">Domains, API tokens and webhooks</a>
          </p>
          <ClaimForm onClaimed={load} />
          <section aria-label="Your links">
            <h1 className="rcpt-title">Your links ({links.length})</h1>
            {links.length === 0 && (
              <p className="rcpt-card">
                No links yet. <a href="/">Create one</a> or claim one you made earlier.
              </p>
            )}
            {links.map((link) => (
              <article key={link.short_url} className="rcpt-card">
                <div className="rcpt-header rcpt-tight">
                  <a href={link.short_url}>{link.short_url}</a>
                  {(link.disabled || link.status !== "active") && (
                    <span className="rcpt-pill rcpt-pill-dead">
                      {link.disabled ? "disabled" : link.status}
                    </span>
                  )}
                </div>
                <p className="rcpt-url">{link.target_url}</p>
                <div className="rcpt-actions">
                  <a href={linkPage("manage", link.code, link.domain)} className="rcpt-btn">
                    Manage
                  </a>
                  <a href={linkPage("receipt", link.code, link.domain)} className="rcpt-btn">
                    View receipt
                  </a>
                </div>
              </article>
            ))}
          </section>
          <PasswordForm />
          <DeleteAccountForm
            onDeleted={() => {
              setEmail(null);
              setLinks([]);
              setDeleted(true);
            }}
          />
        </>
      )}
    </main>
  );
}

function SignInForm({ onSignedIn }: { onSignedIn: () => Promise<void> }) {
  const [mode, setMode] = useState<"login" | "register" | "forgot">("login");
  const [canReset, setCanReset] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const registering = mode === "register";

  useEffect(() => {
    api<{ password_reset?: boolean }>("/api/info").then(
      (info) => setCanReset(info.password_reset === true),
      () => setCanReset(false),
    );
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/api/auth/${mode}`, { method: "POST", body: { email, password } });
      await onSignedIn();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  if (mode === "forgot") {
    return <ForgotForm initialEmail={email} onBack={() => setMode("login")} />;
  }

  return (
    <form onSubmit={submit} className="rcpt-card rcpt-form">
      <h1 className="rcpt-title">{registering ? "Create an account" : "Sign in"}</h1>
      <p className="rcpt-meta">
        An account lets you manage your links without their owner tokens. You can still create
        links without one.
      </p>
      <label>
        Email
        <input
          className="rcpt-input"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
      </label>
      <label>
        Password
        <input
          className="rcpt-input"
          type="password"
          autoComplete={registering ? "new-password" : "current-password"}
          minLength={registering ? 10 : undefined}
          maxLength={256}
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      {registering && (
        <p className="rcpt-meta">
          At least 10 characters.{" "}
          {canReset
            ? "If you forget it, we can email you a link to reset it."
            : "We cannot reset a forgotten password, so keep it somewhere you can find it."}
        </p>
      )}
      {error && (
        <p role="alert" className="rcpt-error">
          {error}
        </p>
      )}
      <button type="submit" disabled={busy} className="rcpt-btn rcpt-btn-primary">
        {registering ? "Create account" : "Sign in"}
      </button>
      <button
        type="button"
        className="rcpt-btn"
        onClick={() => {
          setMode(registering ? "login" : "register");
          setError(null);
        }}
      >
        {registering ? "I already have an account" : "I need an account"}
      </button>
      {canReset && !registering && (
        <button type="button" className="rcpt-btn" onClick={() => setMode("forgot")}>
          Forgot password?
        </button>
      )}
    </form>
  );
}

function ForgotForm({ initialEmail, onBack }: { initialEmail: string; onBack: () => void }) {
  const [email, setEmail] = useState(initialEmail);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api("/api/auth/forgot", { method: "POST", body: { email } });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <form onSubmit={submit} className="rcpt-card rcpt-form">
      <h1 className="rcpt-title">Reset your password</h1>
      {sent ? (
        <p role="status">
          If an account uses {email}, a reset link is on its way. It works for one hour. Check your
          spam folder if you do not see it.
        </p>
      ) : (
        <>
          <label>
            Email
            <input
              className="rcpt-input"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          {error && (
            <p role="alert" className="rcpt-error">
              {error}
            </p>
          )}
          <button type="submit" className="rcpt-btn rcpt-btn-primary">
            Email me a reset link
          </button>
        </>
      )}
      <button type="button" className="rcpt-btn" onClick={onBack}>
        Back to sign in
      </button>
    </form>
  );
}

function ClaimForm({ onClaimed }: { onClaimed: () => Promise<void> }) {
  const [code, setCode] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api(`/api/links/${encodeURIComponent(parseCode(code))}/claim`, {
        method: "POST",
        body: { owner_token: token.trim() },
      });
      setCode("");
      setToken("");
      await onClaimed();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <details className="rcpt-card">
      <summary>Claim a link you made earlier</summary>
      <form onSubmit={submit} className="rcpt-form">
        <label>
          Short link or code
          <input
            className="rcpt-input"
            required
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
        </label>
        <label>
          Owner token
          <input
            className="rcpt-input"
            required
            autoComplete="off"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        </label>
        {error && (
          <p role="alert" className="rcpt-error">
            {error}
          </p>
        )}
        <button type="submit" className="rcpt-btn">
          Claim link
        </button>
      </form>
    </details>
  );
}

function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSaved(false);
    try {
      await api("/api/auth/password", {
        method: "POST",
        body: { current_password: current, new_password: next },
      });
      setCurrent("");
      setNext("");
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <details className="rcpt-card">
      <summary>Change password</summary>
      <form onSubmit={submit} className="rcpt-form">
        <label>
          Current password
          <input
            className="rcpt-input"
            type="password"
            autoComplete="current-password"
            required
            maxLength={256}
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
          />
        </label>
        <label>
          New password
          <input
            className="rcpt-input"
            type="password"
            autoComplete="new-password"
            required
            minLength={10}
            maxLength={256}
            value={next}
            onChange={(e) => setNext(e.target.value)}
          />
        </label>
        <p className="rcpt-meta">
          At least 10 characters. This signs you out everywhere else. API tokens keep working; you
          can revoke them under <a href="/developer">developer settings</a>.
        </p>
        {error && (
          <p role="alert" className="rcpt-error">
            {error}
          </p>
        )}
        {saved && (
          <p role="status" className="rcpt-saved">
            Password changed. Other browsers have been signed out.
          </p>
        )}
        <button type="submit" className="rcpt-btn">
          Save new password
        </button>
      </form>
    </details>
  );
}

function DeleteAccountForm({ onDeleted }: { onDeleted: () => void }) {
  const [password, setPassword] = useState("");
  const [choice, setChoice] = useState<"keep" | "delete" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api("/api/auth/delete", {
        method: "POST",
        body: { current_password: password, delete_links: choice === "delete" },
      });
      onDeleted();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <details className="rcpt-card">
      <summary>Delete account</summary>
      <form onSubmit={submit} className="rcpt-form">
        <p className="rcpt-meta">
          This removes your email address, link pages, API tokens, webhooks and custom domains.
          Links on your custom domains stop working. It cannot be undone.
        </p>
        <fieldset className="rcpt-fieldset">
          <legend>Your other links</legend>
          <label className="rcpt-choice">
            <input
              type="radio"
              name="links"
              required
              checked={choice === "keep"}
              onChange={() => setChoice("keep")}
            />
            Keep them working. Only their owner tokens can still change them.
          </label>
          <label className="rcpt-choice">
            <input
              type="radio"
              name="links"
              required
              checked={choice === "delete"}
              onChange={() => setChoice("delete")}
            />
            Delete them with their snapshots and click counts.
          </label>
        </fieldset>
        <label>
          Password to confirm
          <input
            className="rcpt-input"
            type="password"
            autoComplete="current-password"
            required
            maxLength={256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && (
          <p role="alert" className="rcpt-error">
            {error}
          </p>
        )}
        <button type="submit" className="rcpt-btn rcpt-btn-danger">
          Delete my account
        </button>
      </form>
    </details>
  );
}
