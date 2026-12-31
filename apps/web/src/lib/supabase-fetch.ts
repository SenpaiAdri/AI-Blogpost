export type RetryingFetchOptions = {
  maxRetries?: number;
  retryDelaysMs?: number[];
};

const DEFAULT_MAX_RETRIES = 2;
const DEFAULT_RETRY_DELAYS_MS = [150, 400];

const RETRYABLE_ERROR_CODES = new Set([
  "UND_ERR_SOCKET",
  "ETIMEDOUT",
  "ECONNRESET",
  "ECONNREFUSED",
  "EPIPE",
  "UND_ERR_CONNECT_TIMEOUT",
  "UND_ERR_HEADERS_TIMEOUT",
  "UND_ERR_BODY_TIMEOUT",
]);

const RETRYABLE_ERROR_MESSAGE_RE =
  /fetch failed|other side closed|ETIMEDOUT|ECONNRESET|ECONNREFUSED|EPIPE|timeout/i;

const RETRYABLE_STATUS_CODES = new Set([502, 503, 504, 520, 522, 524]);

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

function isSignalAborted(
  input: RequestInfo | URL,
  init?: RequestInit
): boolean {
  return Boolean(
    init?.signal?.aborted ||
      (input instanceof Request && input.signal?.aborted)
  );
}

export function isRetryableStatus(status: number): boolean {
  return RETRYABLE_STATUS_CODES.has(status);
}

export function isRetryableNetworkError(err: unknown): boolean {
  if (isAbortError(err)) {
    return false;
  }

  let current: unknown = err;
  for (let depth = 0; depth < 4 && current != null; depth++) {
    if (typeof current === "object") {
      const record = current as { code?: unknown; message?: unknown; cause?: unknown };
      if (typeof record.code === "string" && RETRYABLE_ERROR_CODES.has(record.code)) {
        return true;
      }
      if (
        typeof record.message === "string" &&
        RETRYABLE_ERROR_MESSAGE_RE.test(record.message)
      ) {
        return true;
      }
      current = record.cause;
    } else {
      break;
    }
  }

  return false;
}

function sleep(ms: number): Promise<void> {
  if (ms <= 0) {
    return Promise.resolve();
  }
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function createRetryingFetch(
  baseFetch: typeof fetch = fetch,
  options: RetryingFetchOptions = {}
): typeof fetch {
  const maxRetries = Math.max(0, options.maxRetries ?? DEFAULT_MAX_RETRIES);
  const retryDelaysMs = options.retryDelaysMs ?? DEFAULT_RETRY_DELAYS_MS;

  const retrying = async (
    input: RequestInfo | URL,
    init?: RequestInit
  ): Promise<Response> => {
    const method = (
      init?.method ??
      (input instanceof Request ? input.method : undefined) ??
      "GET"
    ).toUpperCase();

    if (method !== "GET" && method !== "HEAD") {
      return baseFetch(input, init);
    }

    for (let attempt = 0; ; attempt++) {
      const canRetry = attempt < maxRetries && !isSignalAborted(input, init);
      let response: Response;

      try {
        response = await baseFetch(input, init);
      } catch (err) {
        if (
          !canRetry ||
          isAbortError(err) ||
          isSignalAborted(input, init) ||
          !isRetryableNetworkError(err)
        ) {
          throw err;
        }
        const delay =
          retryDelaysMs[attempt] ??
          retryDelaysMs[retryDelaysMs.length - 1] ??
          150;
        await sleep(delay);
        continue;
      }

      if (canRetry && isRetryableStatus(response.status)) {
        await response.body?.cancel?.().catch(() => {});
        const delay =
          retryDelaysMs[attempt] ??
          retryDelaysMs[retryDelaysMs.length - 1] ??
          150;
        await sleep(delay);
        continue;
      }

      return response;
    }
  };

  return retrying as typeof fetch;
}

export const retryingFetch = createRetryingFetch();
