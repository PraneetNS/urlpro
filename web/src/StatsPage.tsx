import { useEffect, useState } from "react";
import { api, errorMessage, linkApi, linkPage, recallOwnerToken } from "./api";

interface ValueItem {
  value: string;
  clicks: number;
}

export interface Stats {
  code: string;
  enabled: boolean;
  human: number;
  preview: number;
  crawler: number;
  days: { day: string; human: number; preview: number; crawler: number }[];
  countries: ValueItem[];
  devices: ValueItem[];
  referrers: ValueItem[];
  sources: ValueItem[];
  destinations: ValueItem[];
}

const RANGES = [7, 30, 90];
const number = new Intl.NumberFormat("en-US");

/** Days are UTC dates, so they must not shift with the reader's time zone. */
function formatDay(day: string): string {
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${day}T00:00:00Z`));
}

function countryName(code: string): string {
  try {
    return new Intl.DisplayNames(["en"], { type: "region" }).of(code) ?? code;
  } catch {
    return code;
  }
}

const DEVICE_NAMES: Record<string, string> = {
  mobile: "Phone",
  tablet: "Tablet",
  desktop: "Computer",
};

export function StatsPage({ code }: { code: string }) {
  const [days, setDays] = useState(30);
  const [stats, setStats] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    api<Stats>(linkApi(code, "/stats", { days: String(days) }), {
      ownerToken: recallOwnerToken(code),
    }).then(
      (data) => {
        if (current) {
          setStats(data);
          setError(null);
        }
      },
      (err: unknown) => current && setError(errorMessage(err)),
    );
    return () => {
      current = false;
    };
  }, [code, days]);

  return (
    <main className="rcpt-container">
      <header className="rcpt-header">
        <a href="/" className="rcpt-brand">
          ShortTrace
        </a>
        <a href={linkPage("manage", code)} className="rcpt-btn">
          Manage link
        </a>
      </header>
      <h1 className="rcpt-title">Clicks on /{code}</h1>
      {error && (
        <p role="alert" className="rcpt-error">
          {error} <a href={linkPage("manage", code)}>Open the manage page</a> to enter the owner token.
        </p>
      )}
      <div className="rcpt-actions rcpt-ranges" role="group" aria-label="Time range">
        {RANGES.map((range) => (
          <button
            key={range}
            type="button"
            className="rcpt-btn"
            aria-pressed={range === days}
            onClick={() => setDays(range)}
          >
            {range} days
          </button>
        ))}
      </div>

      {stats && !stats.enabled && (
        <p className="rcpt-card">Click counting is turned off on this server.</p>
      )}
      {stats && (
        <>
          <section className="rcpt-card" aria-label="Totals">
            <p className="rcpt-hero">{number.format(stats.human)}</p>
            <p className="rcpt-meta">clicks by people in the last {stats.days.length} days</p>
            <p className="rcpt-meta">
              Not included: {number.format(stats.preview)} chat and app previews,{" "}
              {number.format(stats.crawler)} bots.
            </p>
          </section>
          <DailyChart days={stats.days} />
          <Ranking
            title="Countries"
            items={stats.countries}
            label={countryName}
            unknown="Unknown country"
          />
          <Ranking title="Devices" items={stats.devices} label={(v) => DEVICE_NAMES[v] ?? v} />
          <Ranking title="Came from" items={stats.referrers} unknown="Direct or not shared" />
          <Ranking
            title="Opened by"
            items={stats.sources}
            label={(v) => (v === "qr" ? "QR code scan" : "Link")}
          />
          {stats.destinations.length > 1 && (
            <Ranking title="Sent to" items={stats.destinations} />
          )}
        </>
      )}
      <footer className="rcpt-footer">
        Days are in UTC. We do not store visitors&apos; IP addresses, so these are clicks, not
        unique people.
      </footer>
    </main>
  );
}

/** Round the top of the axis up to a clean number. */
function niceMax(value: number): number {
  if (value <= 4) {
    return 4;
  }
  const power = 10 ** Math.floor(Math.log10(value));
  return ([1, 2, 4, 5, 10].find((step) => step * power >= value) ?? 10) * power;
}

function DailyChart({ days }: { days: Stats["days"] }) {
  const [active, setActive] = useState<number | null>(null);
  const top = niceMax(Math.max(...days.map((d) => d.human)));
  const shown = active === null ? null : days[active];

  return (
    <section className="rcpt-card" aria-label="Clicks per day">
      <h2 className="rcpt-title">Clicks by people per day</h2>
      <p className="rcpt-meta" aria-live="polite">
        {shown
          ? `${formatDay(shown.day)}: ${number.format(shown.human)} by people, ${number.format(shown.preview)} previews, ${number.format(shown.crawler)} bots`
          : "Point at a day for details."}
      </p>
      <div className="rcpt-chart">
        <div className="rcpt-chart-axis" aria-hidden="true">
          {[top, top / 2, 0].map((tick) => (
            <span key={tick}>{number.format(tick)}</span>
          ))}
        </div>
        <div className="rcpt-chart-plot" onMouseLeave={() => setActive(null)}>
          {days.map((day, index) => (
            <div
              key={day.day}
              className="rcpt-chart-slot"
              data-active={index === active}
              onMouseEnter={() => setActive(index)}
              onClick={() => setActive(index)}
            >
              <div className="rcpt-chart-bar" style={{ height: `${(day.human / top) * 100}%` }} />
            </div>
          ))}
        </div>
      </div>
      <div className="rcpt-chart-dates" aria-hidden="true">
        <span>{formatDay(days[0].day)}</span>
        <span>{formatDay(days[days.length - 1].day)}</span>
      </div>
      <details>
        <summary>Show as a table</summary>
        <table className="rcpt-table">
          <thead>
            <tr>
              <th scope="col">Day</th>
              <th scope="col">People</th>
              <th scope="col">Previews</th>
              <th scope="col">Bots</th>
            </tr>
          </thead>
          <tbody>
            {[...days].reverse().map((day) => (
              <tr key={day.day}>
                <th scope="row">{formatDay(day.day)}</th>
                <td>{number.format(day.human)}</td>
                <td>{number.format(day.preview)}</td>
                <td>{number.format(day.crawler)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}

function Ranking({
  title,
  items,
  label = (value) => value,
  unknown = "Unknown",
}: {
  title: string;
  items: ValueItem[];
  label?: (value: string) => string;
  unknown?: string;
}) {
  if (items.length === 0) {
    return null;
  }
  const most = items[0].clicks;
  return (
    <section className="rcpt-card" aria-label={title}>
      <h2 className="rcpt-title">{title}</h2>
      <ul className="rcpt-ranking">
        {items.map((item) => (
          <li key={item.value}>
            <span className="rcpt-ranking-label">{item.value ? label(item.value) : unknown}</span>
            <span>{number.format(item.clicks)}</span>
            <span
              className="rcpt-ranking-bar"
              style={{ width: `${(item.clicks / most) * 100}%` }}
              aria-hidden="true"
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
