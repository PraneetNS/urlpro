export const API_BASE_URL = (
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000"
).replace(/\/$/, "");

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

function describeError(detail: unknown, status: number): string {
  if (typeof detail === "string") {
    return detail;
  }
  // Field validation errors arrive as a list.
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") {
    return detail[0].msg;
  }
  return `Request failed (HTTP ${status}).`;
}

interface ApiOptions {
  method?: string;
  body?: unknown;
  ownerToken?: string | null;
}

/** Call the ShortTrace API with the sign-in cookie. Throws ApiError with a readable message. */
export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options.ownerToken) {
    headers["X-Owner-Token"] = options.ownerToken;
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method: options.method ?? "GET",
      headers,
      credentials: "include",
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
  } catch {
    throw new ApiError(0, "Could not reach the ShortTrace API. Please try again.");
  }
  const data = (await response.json().catch(() => ({}))) as { detail?: unknown };
  if (!response.ok) {
    throw new ApiError(response.status, describeError(data.detail, response.status));
  }
  return data as T;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}

/** The custom domain named in the page address, if this page is about a link on one. */
const currentDomain = () => new URLSearchParams(window.location.search).get("domain");

/** API path for a link, including its custom domain. */
export function linkApi(
  code: string,
  suffix = "",
  params: Record<string, string> = {},
): string {
  const domain = currentDomain();
  const query = new URLSearchParams(domain ? { ...params, domain } : params).toString();
  return `/api/links/${encodeURIComponent(code)}${suffix}${query && `?${query}`}`;
}

/** Address of a page about a link, including its custom domain. */
export function linkPage(
  page: "manage" | "stats" | "receipt",
  code: string,
  domain: string | null = currentDomain(),
): string {
  const path = page === "receipt" ? `/${code}+` : `/${page}/${code}`;
  return domain ? `${path}?domain=${encodeURIComponent(domain)}` : path;
}

const tokenKey = (code: string) => `rcpt-owner-${currentDomain() ?? ""}${code}`;

/** Owner tokens stay in this tab only and disappear when it closes. */
export function rememberOwnerToken(code: string, token: string): void {
  sessionStorage.setItem(tokenKey(code), token);
}

export function recallOwnerToken(code: string): string | null {
  return sessionStorage.getItem(tokenKey(code));
}
