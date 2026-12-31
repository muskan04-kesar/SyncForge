import type {
  ConnectorGenerateRequest,
  ConnectorGenerateResponse,
  HealthResponse,
  SandboxTestRequest,
  SandboxTestResponse,
  SyncForgeErrorDetail,
} from "../types/syncforge";

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const DEFAULT_CHECKOUT_URL = "https://checkout.dodopayments.com/syncforge-pro";

export function sanitizeSafeExternalUrl(rawUrl?: string | null): string {
  const candidate = (rawUrl ?? "").trim();
  if (candidate.startsWith("https://") || candidate.startsWith("http://")) {
    return candidate;
  }
  return DEFAULT_CHECKOUT_URL;
}

export const CHECKOUT_URL = sanitizeSafeExternalUrl(
  import.meta.env.VITE_CHECKOUT_URL ?? DEFAULT_CHECKOUT_URL
);

export class SyncForgeApiError extends Error {
  readonly status: number;
  readonly errorType: string;
  readonly detail: SyncForgeErrorDetail | null;
  readonly retryAfterSeconds?: number;

  constructor(
    message: string,
    options: {
      status: number;
      errorType?: string;
      detail?: SyncForgeErrorDetail | null;
      retryAfterSeconds?: number;
    }
  ) {
    super(message);
    this.name = "SyncForgeApiError";
    this.status = options.status;
    this.errorType = options.errorType ?? "ApiError";
    this.detail = options.detail ?? null;
    this.retryAfterSeconds = options.retryAfterSeconds;
  }
}

async function parseErrorResponse(response: Response): Promise<SyncForgeApiError> {
  const retryHeader = response.headers.get("Retry-After");
  const retryAfterSeconds = retryHeader ? Number.parseInt(retryHeader, 10) : undefined;

  try {
    const body = (await response.json()) as {
      detail?: SyncForgeErrorDetail | string | Array<{ msg?: string; loc?: unknown[] }>;
    };

    if (body?.detail && typeof body.detail === "object" && !Array.isArray(body.detail)) {
      const detail = body.detail;
      return new SyncForgeApiError(
        detail.message ?? `Request failed with HTTP ${response.status}`,
        {
          status: response.status,
          errorType: detail.error_type ?? `HTTP_${response.status}`,
          detail,
          retryAfterSeconds: detail.retry_after_seconds ?? retryAfterSeconds,
        }
      );
    }

    if (Array.isArray(body?.detail)) {
      const firstMsg = body.detail
        .map((item) => item.msg)
        .filter(Boolean)
        .join("; ");
      return new SyncForgeApiError(
        firstMsg || `Validation failed (HTTP ${response.status})`,
        {
          status: response.status,
          errorType: "ValidationError",
          retryAfterSeconds,
        }
      );
    }

    if (typeof body?.detail === "string") {
      return new SyncForgeApiError(body.detail, {
        status: response.status,
        errorType: `HTTP_${response.status}`,
        retryAfterSeconds,
      });
    }
  } catch {
    // Fall through to generic HTTP error when response is not JSON.
  }

  return new SyncForgeApiError(`Request failed with HTTP ${response.status}`, {
    status: response.status,
    errorType: `HTTP_${response.status}`,
    retryAfterSeconds,
  });
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const response = await fetch(`${API_BASE_URL}/health`, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok) {
    throw await parseErrorResponse(response);
  }
  return (await response.json()) as HealthResponse;
}

export async function generateConnector(
  payload: ConnectorGenerateRequest,
  signal?: AbortSignal
): Promise<ConnectorGenerateResponse> {
  const response = await fetch(`${API_BASE_URL}/api/v1/connectors/generate`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) {
    throw await parseErrorResponse(response);
  }
  return (await response.json()) as ConnectorGenerateResponse;
}

export async function runTestSandbox(
  payload: SandboxTestRequest,
  signal?: AbortSignal
): Promise<SandboxTestResponse> {
  const response = await fetch(`${API_BASE_URL}/test-sandbox`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) {
    throw await parseErrorResponse(response);
  }
  return (await response.json()) as SandboxTestResponse;
}
