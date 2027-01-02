import { useEffect, useState } from "react";
import { API_BASE_URL } from "./api";
import { ReceiptHeader } from "./ui";

interface PublicInfo {
  removal_contact_email: string;
  bot_contact_url: string;
}

const FALLBACK_REMOVAL_EMAIL =
  (import.meta.env.VITE_REMOVAL_EMAIL as string | undefined) ?? "";

export function PrivacyPage() {
  const [info, setInfo] = useState<PublicInfo>({
    removal_contact_email: FALLBACK_REMOVAL_EMAIL,
    bot_contact_url: "",
  });

  useEffect(() => {
    let cancelled = false;
    fetch(`${API_BASE_URL}/api/info`)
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
      <ReceiptHeader
        brand="ShortTrace"
        right={
          <a href="/" className="rcpt-btn">
            Create link
          </a>
        }
      />

      <article className="rcpt-card rcpt-form">
        <h1 className="rcpt-title">Privacy &amp; Removal Contact</h1>

        <section>
          <h2 className="rcpt-section-h2">What ShortTrace records</h2>
          <p className="rcpt-prose">
            When a short link is created, ShortTrace fetches the public destination page and stores
            what our server saw at that time. Full snapshot text stays private; public receipt
            pages only display short changed excerpts (up to 200 characters) and carry{" "}
            <code>noindex</code> tags.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">Sensitive URLs &amp; accounts</h2>
          <p className="rcpt-prose">
            Creating a link needs no account. An account is optional and stores only an email
            address and a password hash, and you can delete it at any time from{" "}
            <a href="/account">/account</a>. ShortTrace does not snapshot URLs that contain tokens,
            keys, or secrets in query parameters or fragments. Owner tokens are shown once at link
            creation and only their cryptographic hash is stored.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">Click counts</h2>
          <p className="rcpt-prose">
            ShortTrace keeps daily click totals, the referring site name, broad device type, and
            when enabled a country code. Visitor IP addresses are never stored with clicks. To stop
            abuse, addresses are kept briefly in request counters and appear in short-lived server
            logs.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">Email alerts</h2>
          <p className="rcpt-prose">
            If you watch a link, we store your email address for that link and use it only for those
            alerts. Every alert has an unsubscribe link.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">What stays in your browser</h2>
          <p className="rcpt-prose">
            What you enter in the <a href="/tools/pocket">pocket receipt</a>, compare, X-ray and QR
            tools is not sent to us. A pocket receipt holds its text in the link itself, so anyone
            with the link can read it and we cannot remove it. Your list of recent links, puzzle
            streak and theme are saved in this browser. The only cookies are for signing in, for
            your theme, and for showing you the same version of a page again when a link&apos;s owner
            runs an A/B test.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">Site owners &amp; robots.txt</h2>
          <p className="rcpt-prose">
            Scheduled re-checks honour <code>robots.txt</code>. Pages can differ by place, device,
            or visitor, so ShortTrace describes what our server saw and never claims legal proof.
          </p>
        </section>

        <section id="removal">
          <h2 className="rcpt-section-h2">Removal contact</h2>
          <p className="rcpt-prose">
            If you are a site owner or need a short link or receipt removed, use the{" "}
            <strong>Report</strong> button on the link&apos;s preview page (<code>/&#123;code&#125;+</code>)
            or contact our removal team directly
            {contactEmail ? (
              <>
                {" "}
                at{" "}
                <a href={`mailto:${contactEmail}`} className="rcpt-mono">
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
