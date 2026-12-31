import { FormEvent, useState } from "react";

export interface RoutingRule {
  url: string;
  device: string | null;
  os: string | null;
  country: string | null;
  region: string | null;
  language: string | null;
}

export interface RoutingVariant {
  url: string;
  weight: number;
}

export interface Routing {
  rules: RoutingRule[];
  variants: RoutingVariant[];
}

interface RuleRow {
  id: number;
  kind: "device" | "geo";
  url: string;
  device: string;
  os: string;
  country: string;
  region: string;
  language: string;
}

interface VariantRow {
  id: number;
  url: string;
  weight: string;
}

let nextId = 1;

const toRow = (rule?: RoutingRule): RuleRow => ({
  id: nextId++,
  kind: rule && (rule.country || rule.language) ? "geo" : "device",
  url: rule?.url ?? "",
  device: rule?.device ?? "",
  os: rule?.os ?? "",
  country: rule?.country ?? "",
  region: rule?.region ?? "",
  language: rule?.language ?? "",
});

const orNull = (value: string) => value.trim() || null;

function toRule(row: RuleRow): RoutingRule {
  const geo = row.kind === "geo";
  return {
    url: row.url.trim(),
    device: geo ? null : orNull(row.device),
    os: geo ? null : orNull(row.os),
    country: geo ? orNull(row.country.toUpperCase()) : null,
    region: geo ? orNull(row.region.toUpperCase()) : null,
    language: geo ? orNull(row.language) : null,
  };
}

export function RoutingForm({
  routing,
  defaultUrl,
  onSave,
}: {
  routing: Routing;
  defaultUrl: string;
  onSave: (routing: Routing) => Promise<boolean>;
}) {
  const [rules, setRules] = useState<RuleRow[]>(() => routing.rules.map(toRow));
  const [variants, setVariants] = useState<VariantRow[]>(() =>
    routing.variants.map((v) => ({ id: nextId++, url: v.url, weight: String(v.weight) })),
  );
  const total = variants.reduce((sum, v) => sum + (Number(v.weight) || 0), 0);

  const setRule = (id: number, change: Partial<RuleRow>) =>
    setRules((rows) => rows.map((row) => (row.id === id ? { ...row, ...change } : row)));
  const setVariant = (id: number, change: Partial<VariantRow>) =>
    setVariants((rows) => rows.map((row) => (row.id === id ? { ...row, ...change } : row)));

  function startSplit() {
    setVariants([
      { id: nextId++, url: defaultUrl, weight: "50" },
      { id: nextId++, url: "", weight: "50" },
    ]);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void onSave({
      rules: rules.map(toRule),
      variants: variants.map((v) => ({ url: v.url.trim(), weight: Number(v.weight) })),
    });
  }

  return (
    <form className="rcpt-card rcpt-form" onSubmit={submit} aria-label="Routing">
      <h2 className="rcpt-title">Routing</h2>
      <p className="rcpt-meta">
        Send some visitors elsewhere. Place and language rules are tried first, then devices, then
        the split test. Everyone else goes to the main destination. All destinations are shown on
        the public receipt.
      </p>

      {rules.map((row, index) => (
        <fieldset key={row.id} className="rcpt-fieldset">
          <legend>Rule {index + 1}</legend>
          <label>
            Match by
            <select
              className="rcpt-input"
              value={row.kind}
              onChange={(e) => setRule(row.id, { kind: e.target.value as RuleRow["kind"] })}
            >
              <option value="device">Device</option>
              <option value="geo">Place or language</option>
            </select>
          </label>
          {row.kind === "device" ? (
            <div className="rcpt-columns">
              <label>
                System
                <select
                  className="rcpt-input"
                  value={row.os}
                  onChange={(e) => setRule(row.id, { os: e.target.value })}
                >
                  <option value="">Any</option>
                  <option value="ios">iOS</option>
                  <option value="android">Android</option>
                  <option value="windows">Windows</option>
                  <option value="macos">macOS</option>
                  <option value="linux">Linux</option>
                </select>
              </label>
              <label>
                Device
                <select
                  className="rcpt-input"
                  value={row.device}
                  onChange={(e) => setRule(row.id, { device: e.target.value })}
                >
                  <option value="">Any</option>
                  <option value="mobile">Phone</option>
                  <option value="tablet">Tablet</option>
                  <option value="desktop">Computer</option>
                </select>
              </label>
            </div>
          ) : (
            <div className="rcpt-columns">
              <label>
                Country
                <input
                  className="rcpt-input"
                  placeholder="IN"
                  maxLength={2}
                  value={row.country}
                  onChange={(e) => setRule(row.id, { country: e.target.value })}
                />
              </label>
              <label>
                Region
                <input
                  className="rcpt-input"
                  placeholder="KA"
                  maxLength={3}
                  value={row.region}
                  onChange={(e) => setRule(row.id, { region: e.target.value })}
                />
              </label>
              <label>
                Language
                <input
                  className="rcpt-input"
                  placeholder="hi"
                  value={row.language}
                  onChange={(e) => setRule(row.id, { language: e.target.value })}
                />
              </label>
            </div>
          )}
          <label>
            Send to
            <input
              className="rcpt-input"
              type="url"
              required
              value={row.url}
              onChange={(e) => setRule(row.id, { url: e.target.value })}
            />
          </label>
          <button
            type="button"
            className="rcpt-btn"
            onClick={() => setRules((rows) => rows.filter((r) => r.id !== row.id))}
          >
            Remove rule {index + 1}
          </button>
        </fieldset>
      ))}
      <button
        type="button"
        className="rcpt-btn"
        onClick={() => setRules((rows) => [...rows, toRow()])}
      >
        Add a rule
      </button>

      {variants.length === 0 ? (
        <button type="button" className="rcpt-btn" onClick={startSplit}>
          Start a split test
        </button>
      ) : (
        <fieldset className="rcpt-fieldset">
          <legend>Split test</legend>
          {variants.map((row, index) => (
            <div key={row.id} className="rcpt-form">
              <label>
                Destination {index + 1}
                <input
                  className="rcpt-input"
                  type="url"
                  required
                  value={row.url}
                  onChange={(e) => setVariant(row.id, { url: e.target.value })}
                />
              </label>
              <label>
                Share {index + 1} (%)
                <input
                  className="rcpt-input"
                  type="number"
                  min={1}
                  max={100}
                  required
                  value={row.weight}
                  onChange={(e) => setVariant(row.id, { weight: e.target.value })}
                />
              </label>
            </div>
          ))}
          <p className={total === 100 ? "rcpt-meta" : "rcpt-error"}>
            Shares add up to {total}%{total === 100 ? "." : ", but must add up to 100%."}
          </p>
          <div className="rcpt-actions">
            <button
              type="button"
              className="rcpt-btn"
              onClick={() =>
                setVariants((rows) => [...rows, { id: nextId++, url: "", weight: "" }])
              }
            >
              Add a destination
            </button>
            <button type="button" className="rcpt-btn" onClick={() => setVariants([])}>
              Stop the split test
            </button>
          </div>
        </fieldset>
      )}
      <button
        type="submit"
        className="rcpt-btn rcpt-btn-primary"
        disabled={variants.length > 0 && total !== 100}
      >
        Save routing
      </button>
    </form>
  );
}
