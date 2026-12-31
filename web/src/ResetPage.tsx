import { FormEvent, useEffect, useState } from "react";
import { api, errorMessage } from "./api";

/** Opened from the reset email. The token is in the part after "#". */
export function ResetPage() {
  const [token] = useState(() => new URLSearchParams(window.location.hash.slice(1)).get("token"));
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Keep the token out of the address bar and the browser history.
  useEffect(() => {
    window.history.replaceState(null, "", "/reset");
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/reset", { method: "POST", body: { token, new_password: password } });
      setDone(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="rcpt-container">
      <header className="rcpt-header">
        <a href="/" className="rcpt-brand">
          ShortTrace
        </a>
      </header>
      {done ? (
        <section className="rcpt-card" role="status">
          <h1 className="rcpt-title">Password changed</h1>
          <p>
            You are signed in here and signed out everywhere else. Your API tokens were revoked.
            If you did not create this account yourself, also check its{" "}
            <a href="/developer">webhooks and domains</a>.
          </p>
          <a href="/account" className="rcpt-btn">
            Go to your account
          </a>
        </section>
      ) : !token ? (
        <section className="rcpt-card">
          <h1 className="rcpt-title">This link is incomplete</h1>
          <p>
            Open the link from the email again, or <a href="/account">ask for a new one</a>.
          </p>
        </section>
      ) : (
        <form onSubmit={submit} className="rcpt-card rcpt-form">
          <h1 className="rcpt-title">Choose a new password</h1>
          <label>
            New password
            <input
              className="rcpt-input"
              type="password"
              autoComplete="new-password"
              required
              minLength={10}
              maxLength={256}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          <p className="rcpt-meta">At least 10 characters. This also revokes your API tokens.</p>
          {error && (
            <p role="alert" className="rcpt-error">
              {error} <a href="/account">Go to sign in</a>
            </p>
          )}
          <button type="submit" disabled={busy} className="rcpt-btn rcpt-btn-primary">
            Save new password
          </button>
        </form>
      )}
    </main>
  );
}
