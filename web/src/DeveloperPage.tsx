import { FormEvent, ReactNode, useCallback, useEffect, useState } from "react";
import { api, ApiError, errorMessage } from "./api";
import { formatTimestampWithZone } from "./format";

interface Domain {
  hostname: string;
  verified: boolean;
  txt_name: string;
  txt_value: string;
}

interface Token {
  id: number;
  name: string;
  scopes: string[];
  expires_at: string | null;
}

interface Webhook {
  id: number;
  url: string;
  events: string[];
}

interface Delivery {
  event: string;
  status: string;
  attempts: number;
  last_error: string | null;
  created_at: string;
}

const SCOPES: [string, string][] = [
  ["links:read", "See links"],
  ["links:write", "Create and change links"],
  ["stats:read", "See click counts"],
  ["domains", "Manage domains"],
  ["webhooks", "Manage webhooks"],
];

const EVENTS: [string, string][] = [
  ["link.click_milestone", "Click milestones"],
  ["link.broken", "Broken links"],
  ["link.flagged", "Flagged links"],
];

export function DeveloperPage() {
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const [domains, setDomains] = useState<Domain[]>([]);
  const [tokens, setTokens] = useState<Token[]>([]);
  const [webhooks, setWebhooks] = useState<Webhook[]>([]);
  const [deliveries, setDeliveries] = useState<Record<number, Delivery[]>>({});
  const [secret, setSecret] = useState<{ label: string; value: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [foundDomains, foundTokens, foundWebhooks] = await Promise.all([
      api<Domain[]>("/api/domains"),
      api<Token[]>("/api/tokens"),
      api<Webhook[]>("/api/webhooks"),
    ]);
    setDomains(foundDomains);
    setTokens(foundTokens);
    setWebhooks(foundWebhooks);
  }, []);

  /** Run an action, reload the lists, and report any failure. */
  const run = useCallback(
    async (action: () => Promise<unknown>) => {
      setError(null);
      try {
        await action();
        await load();
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setNeedsSignIn(true);
        } else {
          setError(errorMessage(err));
        }
      }
    },
    [load],
  );

  useEffect(() => {
    void run(async () => undefined);
  }, [run]);

  const post = <T,>(path: string, body?: unknown) => api<T>(path, { method: "POST", body });
  const remove = (path: string) => run(() => api(path, { method: "DELETE" }));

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
      <h1 className="rcpt-title">Developer settings</h1>
      {needsSignIn && (
        <p className="rcpt-card">
          <a href="/account">Sign in</a> to manage domains, API tokens and webhooks.
        </p>
      )}
      {error && (
        <p role="alert" className="rcpt-error">
          {error}
        </p>
      )}
      {secret && (
        <div role="status" className="rcpt-saved">
          <p className="rcpt-meta">{secret.label} Copy it now. It is shown only this once.</p>
          <code>{secret.value}</code>
        </div>
      )}

      {!needsSignIn && (
        <>
          <section className="rcpt-card" aria-label="Domains">
            <h2 className="rcpt-title">Domains</h2>
            <p className="rcpt-meta">
              Use your own domain for short links. First point it at this server in your DNS
              settings, then add the TXT record shown below to prove it is yours.
            </p>
            {domains.map((domain) => (
              <div key={domain.hostname} className="rcpt-row">
                <strong>{domain.hostname}</strong>{" "}
                <span className="rcpt-meta">{domain.verified ? "Verified" : "Not verified"}</span>
                {!domain.verified && (
                  <p className="rcpt-url">
                    TXT record <code>{domain.txt_name}</code> with value{" "}
                    <code>{domain.txt_value}</code>
                  </p>
                )}
                <div className="rcpt-actions">
                  {!domain.verified && (
                    <button
                      type="button"
                      className="rcpt-btn"
                      onClick={() => run(() => post(`/api/domains/${domain.hostname}/verify`))}
                    >
                      Check {domain.hostname}
                    </button>
                  )}
                  <button
                    type="button"
                    className="rcpt-btn"
                    onClick={() => remove(`/api/domains/${domain.hostname}`)}
                  >
                    Remove {domain.hostname}
                  </button>
                </div>
              </div>
            ))}
            <SimpleForm
              button="Add domain"
              onSubmit={(data) =>
                run(() => post("/api/domains", { hostname: data.get("hostname") }))
              }
            >
              <label>
                Domain name
                <input className="rcpt-input" name="hostname" placeholder="go.example.com" required />
              </label>
            </SimpleForm>
          </section>

          <section className="rcpt-card" aria-label="API tokens">
            <h2 className="rcpt-title">API tokens</h2>
            {tokens.map((token) => (
              <div key={token.id} className="rcpt-row">
                <strong>{token.name}</strong>
                <p className="rcpt-meta">
                  {token.scopes.join(", ")}
                  {token.expires_at
                    ? ` · Expires ${formatTimestampWithZone(token.expires_at)}`
                    : " · Does not expire"}
                </p>
                <button
                  type="button"
                  className="rcpt-btn"
                  onClick={() => remove(`/api/tokens/${token.id}`)}
                >
                  Revoke {token.name}
                </button>
              </div>
            ))}
            <SimpleForm
              button="Create token"
              onSubmit={(data) =>
                run(async () => {
                  const made = await post<{ token: string }>("/api/tokens", {
                    name: data.get("name"),
                    scopes: data.getAll("scopes"),
                    expires_in_days: Number(data.get("days")) || null,
                  });
                  setSecret({ label: "Your new API token.", value: made.token });
                })
              }
            >
              <label>
                Token name
                <input className="rcpt-input" name="name" maxLength={80} required />
              </label>
              <Choices legend="What it may do" name="scopes" options={SCOPES} />
              <label>
                Expires after (days)
                <input
                  className="rcpt-input"
                  name="days"
                  type="number"
                  min={1}
                  max={3650}
                  defaultValue={90}
                />
              </label>
            </SimpleForm>
          </section>

          <section className="rcpt-card" aria-label="Webhooks">
            <h2 className="rcpt-title">Webhooks</h2>
            <p className="rcpt-meta">
              We send a signed POST request when something happens to one of your links.
            </p>
            {webhooks.map((webhook) => (
              <div key={webhook.id} className="rcpt-row">
                <p className="rcpt-url">{webhook.url}</p>
                <p className="rcpt-meta">{webhook.events.join(", ")}</p>
                <div className="rcpt-actions">
                  <button
                    type="button"
                    className="rcpt-btn"
                    onClick={() => run(() => post(`/api/webhooks/${webhook.id}/test`))}
                  >
                    Send a test
                  </button>
                  <button
                    type="button"
                    className="rcpt-btn"
                    onClick={() =>
                      run(async () => {
                        const found = await api<Delivery[]>(
                          `/api/webhooks/${webhook.id}/deliveries`,
                        );
                        setDeliveries((all) => ({ ...all, [webhook.id]: found }));
                      })
                    }
                  >
                    Recent deliveries
                  </button>
                  <button
                    type="button"
                    className="rcpt-btn"
                    onClick={() => remove(`/api/webhooks/${webhook.id}`)}
                  >
                    Remove
                  </button>
                </div>
                {deliveries[webhook.id]?.length === 0 && (
                  <p className="rcpt-meta">Nothing sent yet.</p>
                )}
                {deliveries[webhook.id]?.map((delivery, index) => (
                  <p key={index} className="rcpt-meta">
                    {formatTimestampWithZone(delivery.created_at)}: {delivery.event},{" "}
                    {delivery.status} ({delivery.attempts} attempts)
                    {delivery.last_error && ` · ${delivery.last_error}`}
                  </p>
                ))}
              </div>
            ))}
            <SimpleForm
              button="Add webhook"
              onSubmit={(data) =>
                run(async () => {
                  const made = await post<{ secret: string }>("/api/webhooks", {
                    url: data.get("url"),
                    events: data.getAll("events"),
                  });
                  setSecret({ label: "The signing secret for this webhook.", value: made.secret });
                })
              }
            >
              <label>
                Webhook address
                <input
                  className="rcpt-input"
                  name="url"
                  type="url"
                  placeholder="https://"
                  required
                />
              </label>
              <Choices legend="Tell me about" name="events" options={EVENTS} />
            </SimpleForm>
          </section>
        </>
      )}
    </main>
  );
}

function SimpleForm({
  button,
  onSubmit,
  children,
}: {
  button: string;
  onSubmit: (data: FormData) => Promise<void>;
  children: ReactNode;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    await onSubmit(new FormData(form));
    form.reset();
  }
  return (
    <form className="rcpt-form rcpt-row" onSubmit={submit}>
      {children}
      <button type="submit" className="rcpt-btn">
        {button}
      </button>
    </form>
  );
}

function Choices({
  legend,
  name,
  options,
}: {
  legend: string;
  name: string;
  options: [string, string][];
}) {
  return (
    <fieldset className="rcpt-fieldset">
      <legend>{legend}</legend>
      {options.map(([value, label]) => (
        <label key={value} className="rcpt-choice">
          <input type="checkbox" name={name} value={value} /> {label}
        </label>
      ))}
    </fieldset>
  );
}
