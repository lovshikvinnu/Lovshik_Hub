import type { ErrorDetail, ProblemDetails } from "./types";

export class HubProblemError extends Error {
  readonly status: number;
  readonly code: string;
  readonly title: string;
  readonly detail: string;
  readonly type: string;
  readonly requestId: string | null;
  readonly errors: ErrorDetail[];

  constructor(problem: ProblemDetails) {
    super(problem.detail || problem.title || "Request failed.");
    this.name = "HubProblemError";
    this.status = problem.status;
    this.code = problem.code;
    this.title = problem.title;
    this.detail = problem.detail;
    this.type = problem.type;
    this.requestId = problem.request_id ?? null;
    this.errors = problem.errors ?? [];
  }
}

interface ClientCallbacks {
  getCsrfToken: () => string | null;
  onUnauthorized: () => void;
  onCsrfMismatch: () => Promise<boolean>;
}

let callbacks: ClientCallbacks = {
  getCsrfToken: () => null,
  onUnauthorized: () => undefined,
  onCsrfMismatch: async () => false,
};

export function configureApiClient(next: ClientCallbacks): void {
  callbacks = next;
}

export interface ApiRequestOptions extends Omit<RequestInit, "body" | "credentials"> {
  body?: unknown;
  skipUnauthorizedHandler?: boolean;
  skipCsrfRefresh?: boolean;
}

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

function parseFallbackProblem(status: number, statusText: string): ProblemDetails {
  return {
    type: "urn:lovshik-hub:problem:http-error",
    title: statusText || `HTTP ${status}`,
    status,
    detail: statusText || "The request could not be completed.",
    instance: "",
    code: status === 401 ? "AUTH_REQUIRED" : "HTTP_ERROR",
  };
}

export async function apiFetch<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const {
    body,
    headers: rawHeaders,
    method = "GET",
    skipUnauthorizedHandler = false,
    skipCsrfRefresh = false,
    ...rest
  } = options;

  const upperMethod = method.toUpperCase();
  const headers = new Headers(rawHeaders);
  headers.set("Accept", "application/json, application/problem+json");

  let serializedBody: BodyInit | undefined;
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    serializedBody = JSON.stringify(body);
  }

  if (!SAFE_METHODS.has(upperMethod)) {
    const csrfToken = callbacks.getCsrfToken();
    if (csrfToken) {
      headers.set("X-CSRF-Token", csrfToken);
    }
  }

  const response = await fetch(path, {
    ...rest,
    method: upperMethod,
    headers,
    body: serializedBody,
    credentials: "same-origin",
  });

  if (response.ok) {
    if (response.status === 204 || response.headers.get("content-length") === "0") {
      return undefined as T;
    }
    const contentType = response.headers.get("content-type") ?? "";
    if (!contentType.includes("json")) {
      return undefined as T;
    }
    return (await response.json()) as T;
  }

  let problem: ProblemDetails;
  try {
    const parsed = (await response.json()) as Partial<ProblemDetails>;
    if (parsed && typeof parsed.code === "string" && typeof parsed.detail === "string") {
      problem = {
        type: parsed.type ?? "urn:lovshik-hub:problem:error",
        title: parsed.title ?? response.statusText,
        status: parsed.status ?? response.status,
        detail: parsed.detail,
        instance: parsed.instance ?? path,
        code: parsed.code,
        request_id: parsed.request_id ?? null,
        errors: Array.isArray(parsed.errors) ? parsed.errors : null,
      };
    } else {
      problem = parseFallbackProblem(response.status, response.statusText);
    }
  } catch {
    problem = parseFallbackProblem(response.status, response.statusText);
  }

  if (response.status === 401 && !skipUnauthorizedHandler) {
    callbacks.onUnauthorized();
  }

  // Refresh the in-memory CSRF token once, but NEVER silently replay the mutated request.
  if (
    response.status === 403 &&
    problem.code === "CSRF_VALIDATION_FAILED" &&
    !skipCsrfRefresh
  ) {
    const refreshed = await callbacks.onCsrfMismatch();
    if (refreshed) {
      throw new HubProblemError({
        ...problem,
        detail: "Your security token was refreshed. Please retry your action.",
      });
    }
  }

  throw new HubProblemError(problem);
}
