import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createRetryingFetch } from '../src/lib/supabase-fetch.ts';

function makeNetworkError(code, message = 'fetch failed') {
  const err = new TypeError(message);
  err.cause = { code };
  return err;
}

function makeCancelableResponse(status, body = 'error') {
  let cancelled = false;
  const response = new Response(body, { status });
  const originalCancel = response.body?.cancel.bind(response.body);
  Object.defineProperty(response, 'body', {
    value: {
      cancel: async () => {
        cancelled = true;
        if (originalCancel) {
          await originalCancel();
        }
      },
    },
  });
  return { response, wasCancelled: () => cancelled };
}

test('retries transient TypeError fetch failed errors with UND_ERR_SOCKET and ETIMEDOUT causes on GET', async () => {
  const errors = [
    makeNetworkError('UND_ERR_SOCKET'),
    makeNetworkError('ETIMEDOUT'),
  ];
  let attempts = 0;
  const baseFetch = async () => {
    const err = errors[attempts];
    attempts += 1;
    if (err) {
      throw err;
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  };

  const retryingFetch = createRetryingFetch(baseFetch, { retryDelaysMs: [0, 0] });
  const res = await retryingFetch('https://example.supabase.co/rest/v1/posts', { method: 'GET' });
  assert.equal(res.status, 200);
  assert.equal(attempts, 3);
});

test('retries transient 502, 503, 504, and 522 responses on GET and cancels discarded bodies', async () => {
  for (const status of [502, 503, 504, 522]) {
    let attempts = 0;
    const discarded = makeCancelableResponse(status, 'bad gateway');
    const baseFetch = async () => {
      attempts += 1;
      if (attempts === 1) {
        return discarded.response;
      }
      return new Response(JSON.stringify({ status }), { status: 200 });
    };

    const retryingFetch = createRetryingFetch(baseFetch, { retryDelaysMs: [0, 0] });
    const res = await retryingFetch('https://example.supabase.co/rest/v1/tags');
    assert.equal(res.status, 200, `expected 200 after retrying ${status}`);
    assert.equal(attempts, 2, `expected 2 attempts for ${status}`);
    assert.equal(discarded.wasCancelled(), true, `expected body cancel for ${status}`);
  }
});

test('does not retry POST, PATCH, or DELETE on network error or 503', async () => {
  for (const method of ['POST', 'PATCH', 'DELETE']) {
    let netAttempts = 0;
    const netFetch = createRetryingFetch(
      async () => {
        netAttempts += 1;
        throw makeNetworkError('UND_ERR_SOCKET');
      },
      { retryDelaysMs: [0, 0] }
    );
    await assert.rejects(() =>
      netFetch('https://example.supabase.co/rest/v1/posts', { method })
    );
    assert.equal(netAttempts, 1, `expected no retry for ${method} network error`);

    let statusAttempts = 0;
    const statusFetch = createRetryingFetch(
      async () => {
        statusAttempts += 1;
        return new Response('unavailable', { status: 503 });
      },
      { retryDelaysMs: [0, 0] }
    );
    const res = await statusFetch('https://example.supabase.co/rest/v1/posts', { method });
    assert.equal(res.status, 503);
    assert.equal(statusAttempts, 1, `expected no retry for ${method} 503`);
  }
});

test('does not retry 4xx responses', async () => {
  for (const status of [401, 404]) {
    let attempts = 0;
    const retryingFetch = createRetryingFetch(
      async () => {
        attempts += 1;
        return new Response('client error', { status });
      },
      { retryDelaysMs: [0, 0] }
    );
    const res = await retryingFetch('https://example.supabase.co/rest/v1/posts', { method: 'GET' });
    assert.equal(res.status, status);
    assert.equal(attempts, 1);
  }
});

test('does not retry AbortError or already-aborted AbortSignal', async () => {
  let abortErrAttempts = 0;
  const abortErrFetch = createRetryingFetch(
    async () => {
      abortErrAttempts += 1;
      const err = new Error('aborted');
      err.name = 'AbortError';
      throw err;
    },
    { retryDelaysMs: [0, 0] }
  );
  await assert.rejects(
    () => abortErrFetch('https://example.supabase.co/rest/v1/posts', { method: 'GET' }),
    { name: 'AbortError' }
  );
  assert.equal(abortErrAttempts, 1);

  const controller = new AbortController();
  controller.abort();
  let abortedSignalAttempts = 0;
  const abortedSignalFetch = createRetryingFetch(
    async () => {
      abortedSignalAttempts += 1;
      throw makeNetworkError('ECONNRESET');
    },
    { retryDelaysMs: [0, 0] }
  );
  await assert.rejects(() =>
    abortedSignalFetch('https://example.supabase.co/rest/v1/posts', {
      method: 'GET',
      signal: controller.signal,
    })
  );
  assert.equal(abortedSignalAttempts, 1);

  const reqController = new AbortController();
  reqController.abort();
  let reqAbortedAttempts = 0;
  const reqAbortedFetch = createRetryingFetch(
    async () => {
      reqAbortedAttempts += 1;
      return new Response('unavailable', { status: 503 });
    },
    { retryDelaysMs: [0, 0] }
  );
  const req = new Request('https://example.supabase.co/rest/v1/posts', {
    method: 'GET',
    signal: reqController.signal,
  });
  const res = await reqAbortedFetch(req);
  assert.equal(res.status, 503);
  assert.equal(reqAbortedAttempts, 1);
});

test('rethrows error and returns final 503 response after exhausting maxRetries', async () => {
  let netAttempts = 0;
  const lastErr = makeNetworkError('ECONNRESET', 'fetch failed');
  const netFetch = createRetryingFetch(
    async () => {
      netAttempts += 1;
      throw lastErr;
    },
    { maxRetries: 2, retryDelaysMs: [0, 0] }
  );
  await assert.rejects(
    () => netFetch('https://example.supabase.co/rest/v1/posts', { method: 'GET' }),
    (err) => err === lastErr
  );
  assert.equal(netAttempts, 3);

  let statusAttempts = 0;
  const cancelled = [];
  const statusFetch = createRetryingFetch(
    async () => {
      statusAttempts += 1;
      const item = makeCancelableResponse(503, `attempt-${statusAttempts}`);
      cancelled.push(item.wasCancelled);
      return item.response;
    },
    { maxRetries: 2, retryDelaysMs: [0, 0] }
  );
  const res = await statusFetch('https://example.supabase.co/rest/v1/posts', { method: 'GET' });
  assert.equal(res.status, 503);
  assert.equal(statusAttempts, 3);
  assert.equal(cancelled[0](), true);
  assert.equal(cancelled[1](), true);
  assert.equal(cancelled[2](), false);
});

test('does not retry non-network TypeError such as Invalid URL', async () => {
  let attempts = 0;
  const typeErr = new TypeError('Invalid URL');
  const retryingFetch = createRetryingFetch(
    async () => {
      attempts += 1;
      throw typeErr;
    },
    { retryDelaysMs: [0, 0] }
  );
  await assert.rejects(
    () => retryingFetch('https://example.supabase.co/rest/v1/posts', { method: 'GET' }),
    (err) => err === typeErr
  );
  assert.equal(attempts, 1);
});
