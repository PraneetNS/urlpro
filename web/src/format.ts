export function formatTimestampWithZone(iso: string | null): string {
  if (!iso) {
    return "an earlier check";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return new Intl.DateTimeFormat("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "short",
  }).format(date);
}

/** Accept a bare code, a short link or a receipt link. */
export function parseCode(input: string): string {
  const last = input.trim().replace(/\/+$/, "").split("/").pop() ?? "";
  return last.replace(/\+$/, "");
}

/** Format a stored time for a datetime-local input, in the browser's own time zone. */
export function toLocalInput(iso: string | null): string {
  if (!iso) {
    return "";
  }
  const date = new Date(iso);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** Routing changes add or remove a destination; other edits replace the main one. */
export function describeEdit(edit: { old_url: string | null; new_url: string | null }): string {
  if (edit.old_url && edit.new_url) {
    return `${edit.old_url} → ${edit.new_url}`;
  }
  return edit.new_url ? `Added ${edit.new_url}` : `Removed ${edit.old_url}`;
}
