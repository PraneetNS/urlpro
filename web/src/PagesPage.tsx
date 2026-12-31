import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError, errorMessage } from "./api";

interface PageItem {
  title: string;
  code: string;
  domain: string | null;
}

interface BioPage {
  slug: string;
  url: string;
  title: string;
  bio: string;
  items: PageItem[];
  blocked: boolean;
}

interface OwnedLink {
  code: string;
  domain: string | null;
  short_url: string;
  target_url: string;
}

const EMPTY: BioPage = { slug: "", url: "", title: "", bio: "", items: [], blocked: false };

export function PagesPage() {
  const [pages, setPages] = useState<BioPage[]>([]);
  const [links, setLinks] = useState<OwnedLink[]>([]);
  const [editing, setEditing] = useState<BioPage | null>(null);
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setPages(await api<BioPage[]>("/api/pages"));
      setLinks(await api<OwnedLink[]>("/api/auth/links"));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setNeedsSignIn(true);
      } else {
        setError(errorMessage(err));
      }
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function run(action: () => Promise<unknown>) {
    setError(null);
    try {
      await action();
      setEditing(null);
      await load();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  function save(page: BioPage) {
    const { slug, title, bio, items } = page;
    const isNew = editing?.slug === "";
    return run(() =>
      isNew
        ? api("/api/pages", { method: "POST", body: { slug, title, bio, items } })
        : api(`/api/pages/${slug}`, { method: "PUT", body: { title, bio, items } }),
    );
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
      <h1 className="rcpt-title">Link pages</h1>
      <p className="rcpt-meta">One public page that lists several of your short links.</p>
      {error && (
        <p role="alert" className="rcpt-error">
          {error}
        </p>
      )}
      {needsSignIn && (
        <p className="rcpt-card">
          <a href="/account">Sign in</a> to make a page.
        </p>
      )}

      {editing ? (
        <PageForm
          page={editing}
          links={links}
          onSave={save}
          onCancel={() => {
            setEditing(null);
            setError(null);
          }}
        />
      ) : (
        <>
          {pages.map((page) => (
            <article key={page.slug} className="rcpt-card">
              <h2 className="rcpt-title">{page.title}</h2>
              <p className="rcpt-url">
                <a href={page.url}>{page.url}</a>
              </p>
              {page.blocked && (
                <p className="rcpt-error">An administrator has blocked this page.</p>
              )}
              <div className="rcpt-actions">
                <button type="button" className="rcpt-btn" onClick={() => setEditing(page)}>
                  Edit {page.slug}
                </button>
                <button
                  type="button"
                  className="rcpt-btn rcpt-btn-danger"
                  onClick={() => run(() => api(`/api/pages/${page.slug}`, { method: "DELETE" }))}
                >
                  Delete {page.slug}
                </button>
              </div>
            </article>
          ))}
          {!needsSignIn && (
            <button
              type="button"
              className="rcpt-btn rcpt-btn-primary"
              onClick={() => setEditing(EMPTY)}
            >
              New page
            </button>
          )}
        </>
      )}
    </main>
  );
}

const linkKey = (link: { code: string; domain: string | null }) =>
  `${link.domain ?? ""}/${link.code}`;

function PageForm({
  page,
  links,
  onSave,
  onCancel,
}: {
  page: BioPage;
  links: OwnedLink[];
  onSave: (page: BioPage) => Promise<void>;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState(page);
  const [picked, setPicked] = useState("");
  const set = (change: Partial<BioPage>) => setDraft((prev) => ({ ...prev, ...change }));
  const setItems = (change: (items: PageItem[]) => PageItem[]) =>
    setDraft((prev) => ({ ...prev, items: change(prev.items) }));

  function addPicked() {
    const link = links.find((candidate) => linkKey(candidate) === picked);
    if (link) {
      const title = new URL(link.target_url).hostname;
      setItems((items) => [...items, { title, code: link.code, domain: link.domain }]);
      setPicked("");
    }
  }

  return (
    <form
      className="rcpt-card rcpt-form"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        void onSave(draft);
      }}
    >
      {page.slug === "" && (
        <label>
          Page address: /p/
          <input
            className="rcpt-input"
            required
            pattern="[A-Za-z0-9][A-Za-z0-9_\-]{2,31}"
            title="3 to 32 letters, digits, hyphens or underscores"
            value={draft.slug}
            onChange={(e) => set({ slug: e.target.value })}
          />
        </label>
      )}
      <label>
        Title
        <input
          className="rcpt-input"
          required
          maxLength={120}
          value={draft.title}
          onChange={(e) => set({ title: e.target.value })}
        />
      </label>
      <label>
        About
        <textarea
          className="rcpt-input"
          rows={3}
          maxLength={500}
          value={draft.bio}
          onChange={(e) => set({ bio: e.target.value })}
        />
      </label>
      {draft.items.map((item, index) => (
        <div key={index} className="rcpt-row rcpt-form">
          <label>
            Label for /{item.code}
            <input
              className="rcpt-input"
              required
              maxLength={120}
              value={item.title}
              onChange={(e) =>
                setItems((items) =>
                  items.map((old, i) => (i === index ? { ...old, title: e.target.value } : old)),
                )
              }
            />
          </label>
          <div className="rcpt-actions">
            <button
              type="button"
              className="rcpt-btn"
              disabled={index === 0}
              aria-label={`Move ${item.title} up`}
              onClick={() =>
                setItems((items) => {
                  const next = [...items];
                  [next[index - 1], next[index]] = [next[index], next[index - 1]];
                  return next;
                })
              }
            >
              Move up
            </button>
            <button
              type="button"
              className="rcpt-btn"
              aria-label={`Remove ${item.title}`}
              onClick={() => setItems((items) => items.filter((_, i) => i !== index))}
            >
              Remove
            </button>
          </div>
        </div>
      ))}
      <label>
        Add one of your links
        <select
          className="rcpt-input"
          value={picked}
          onChange={(e) => setPicked(e.target.value)}
        >
          <option value="">Choose a link</option>
          {links.map((link) => (
            <option key={linkKey(link)} value={linkKey(link)}>
              {link.short_url} ({link.target_url})
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="rcpt-btn" disabled={!picked} onClick={addPicked}>
        Add link
      </button>
      <button type="submit" className="rcpt-btn rcpt-btn-primary">
        Save page
      </button>
      <button type="button" className="rcpt-btn" onClick={onCancel}>
        Cancel
      </button>
    </form>
  );
}
