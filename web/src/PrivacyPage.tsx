import { useEffect, useState } from "react";

interface PublicInfo {
  removal_contact_email: string;
  bot_contact_url: string;
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";
const FALLBACK_REMOVAL_EMAIL =
  (import.meta.env.VITE_REMOVAL_EMAIL as string | undefined) ?? "";

export function PrivacyPage() {
  const [info, setInfo] = useState<PublicInfo>({
    removal_contact_email: FALLBACK_REMOVAL_EMAIL,
    bot_contact_url: "",
  });

  useEffect(() => {
    let cancelled = false;
    fetch(`${API_BASE_URL.replace(/\/$/, "")}/api/info`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data: PublicInfo | null) => {
        if (!cancelled && data) {
          setInfo({
            removal_contact_email: data.removal_contact_email || FALLBACK_REMOVAL_EMAIL,
            bot_contact_url: data.bot_contact_url || "",
          });
        }
      })
      .catch(() => {
        // Keep fallback contact email if API is unavailable.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const contactEmail = info.removal_contact_email.trim();

  return (
    <main className="rcpt-container">
      <header className="rcpt-header">
        <a href="/" className="rcpt-brand">
          ShortTrace
        </a>
        <a href="/" className="rcpt-btn">
          Create link
        </a>
      </header>

      <article className="rcpt-card" style={{ display: "grid", gap: "0.75rem" }}>
        <h1 className="rcpt-title" style={{ margin: 0 }}>
          Privacy &amp; Removal Contact
        </h1>

        <section>
          <h2 style={{ fontSize: "1rem", marginBottom: "0.35rem" }}>What ShortTrace records</h2>
          <p style={{ margin: 0, color: "#334155" }}>
            When a short link is created, ShortTrace fetches the public destination page and stores
            what our server saw at that time. Full snapshot text stays private; public receipt
            pages only display short changed excerpts (up to 200 characters) and carry{" "}
            <code>noindex</code> tags.
          </p>
        </section>

        <section>
          <h2 style={{ fontSize: "1rem", marginBottom: "0.35rem" }}>
            Sensitive URLs &amp; accounts
          </h2>
          <p style={{ margin: 0, color: "#334155" }}>
            You can create links without an account. If you make one, we store your email address
            and a hash of your password, and set one sign-in cookie that lasts up to 30 days. You
            can delete your account on the account page. If you reset or change your password,
            our email provider delivers a message to your address. Copies in our database backups
            disappear when those backups expire.
            ShortTrace does not snapshot URLs that contain tokens, keys, or secrets in query
            parameters or fragments. Owner tokens, link passwords and one-time codes are stored
            only as hashes. To stop password guessing we count attempts under a hash of the
            visitor&apos;s IP address, and delete old counts after about a day. Links that run a
            split test set one cookie for that link, so you keep seeing the same version.
          </p>
        </section>

        <section>
          <h2 style={{ fontSize: "1rem", marginBottom: "0.35rem" }}>Click counts</h2>
          <p style={{ margin: 0, color: "#334155" }}>
            For each click we may store the time, country, device type, the name of the site you
            came from and whether it looked like a person or a bot. We do not store your IP address
            with it. Single clicks are deleted after 90 days and only daily totals are kept.
          </p>
        </section>

        <section>
          <h2 style={{ fontSize: "1rem", marginBottom: "0.35rem" }}>
            Site owners &amp; robots.txt
          </h2>
          <p style={{ margin: 0, color: "#334155" }}>
            Scheduled re-checks honour <code>robots.txt</code>. Pages can differ by place, device,
            or visitor, so ShortTrace describes what our server saw and never claims legal proof.
          </p>
        </section>

        <section id="removal">
          <h2 style={{ fontSize: "1rem", marginBottom: "0.35rem" }}>Removal contact</h2>
          <p style={{ margin: 0, color: "#334155" }}>
            If you are a site owner or need a short link or receipt removed, use the{" "}
            <strong>Report</strong> button on the link&apos;s preview page (<code>/&#123;code&#125;+</code>)
            or contact our removal team directly
            {contactEmail ? (
              <>
                {" "}
                at{" "}
                <a href={`mailto:${contactEmail}`} style={{ fontWeight: 600 }}>
                  {contactEmail}
                </a>
                .
              </>
            ) : (
              "."
            )}
          </p>
        </section>
      </article>
    </main>
  );
}
