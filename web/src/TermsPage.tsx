import { useEffect, useState } from "react";
import { API_BASE_URL } from "./api";
import { ReceiptHeader } from "./ui";

const FALLBACK_ABUSE_EMAIL =
  (import.meta.env.VITE_REMOVAL_EMAIL as string | undefined) ?? "";

export function TermsPage() {
  const [abuseEmail, setAbuseEmail] = useState(FALLBACK_ABUSE_EMAIL);

  useEffect(() => {
    let cancelled = false;
    fetch(`${API_BASE_URL}/api/info`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { removal_contact_email?: string } | null) => {
        if (!cancelled && data?.removal_contact_email) {
          setAbuseEmail(data.removal_contact_email);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const contact = abuseEmail.trim();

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
        <h1 className="rcpt-title">Terms of Use &amp; Abuse Contact</h1>

        <section>
          <h2 className="rcpt-section-h2">Service scope</h2>
          <p className="rcpt-prose">
            ShortTrace creates short links, records what our server saw on public pages at check
            time, and highlights confirmed changes and automated risk signals. Snapshots are not
            legal proof and pages can differ by location, device, or visitor.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">Prohibited use</h2>
          <p className="rcpt-prose">
            Do not use ShortTrace for phishing, malware distribution, credential harvesting, open
            redirects, spam, or illegal content. Links matching threat feeds or abuse reports may
            be blocked immediately without notice.
          </p>
        </section>

        <section>
          <h2 className="rcpt-section-h2">Abuse &amp; removal contact</h2>
          <p className="rcpt-prose">
            Report abusive links directly on any receipt page (<code>/&#123;code&#125;+</code>) or
            contact our abuse team
            {contact ? (
              <>
                {" "}
                at{" "}
                <a href={`mailto:${contact}`} className="rcpt-mono">
                  {contact}
                </a>
                .
              </>
            ) : (
              "."
            )}
          </p>
        </section>

        <p className="rcpt-meta">
          See also <a href="/privacy">Privacy &amp; removal contact</a>.
        </p>
      </article>
    </main>
  );
}
