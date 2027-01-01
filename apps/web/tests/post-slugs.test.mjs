import assert from 'node:assert/strict';
import { test } from 'node:test';
import { paginatePostSlugs } from '../src/lib/post-slugs.ts';

test('paginates across multiple pages using keyset afterId cursor until empty page', async () => {
  const pages = [
    [
      { id: '001', slug: 'first-post' },
      { id: '002', slug: 'second-post' },
    ],
    [
      { id: '003', slug: 'third-post' },
    ],
    [],
  ];
  const calls = [];

  const slugs = await paginatePostSlugs(async ({ afterId, pageSize }) => {
    calls.push({ afterId, pageSize });
    return { data: pages.shift(), error: null };
  }, 2);

  assert.deepEqual(slugs, [
    { slug: 'first-post' },
    { slug: 'second-post' },
    { slug: 'third-post' },
  ]);
  assert.deepEqual(calls, [
    { afterId: null, pageSize: 2 },
    { afterId: '002', pageSize: 2 },
    { afterId: '003', pageSize: 2 },
  ]);
});

test('handles exact multiple of pageSize by fetching trailing empty page cleanly', async () => {
  const pages = [
    [
      { id: '001', slug: 'post-a' },
      { id: '002', slug: 'post-b' },
    ],
    [
      { id: '003', slug: 'post-c' },
      { id: '004', slug: 'post-d' },
    ],
    [],
  ];
  const calls = [];

  const slugs = await paginatePostSlugs(async ({ afterId, pageSize }) => {
    calls.push({ afterId, pageSize });
    return { data: pages.shift(), error: null };
  }, 2);

  assert.deepEqual(slugs, [
    { slug: 'post-a' },
    { slug: 'post-b' },
    { slug: 'post-c' },
    { slug: 'post-d' },
  ]);
  assert.deepEqual(calls, [
    { afterId: null, pageSize: 2 },
    { afterId: '002', pageSize: 2 },
    { afterId: '004', pageSize: 2 },
  ]);
});

test('continues paginating when server returns fewer rows than pageSize', async () => {
  const pages = [
    [
      { id: '001', slug: 'capped-1' },
      { id: '002', slug: 'capped-2' },
    ],
    [
      { id: '003', slug: 'capped-3' },
      { id: '004', slug: 'capped-4' },
    ],
    [
      { id: '005', slug: 'capped-5' },
    ],
    [],
  ];
  const calls = [];

  const slugs = await paginatePostSlugs(async ({ afterId, pageSize }) => {
    calls.push({ afterId, pageSize });
    return { data: pages.shift(), error: null };
  }, 1000);

  assert.deepEqual(slugs, [
    { slug: 'capped-1' },
    { slug: 'capped-2' },
    { slug: 'capped-3' },
    { slug: 'capped-4' },
    { slug: 'capped-5' },
  ]);
  assert.deepEqual(calls, [
    { afterId: null, pageSize: 1000 },
    { afterId: '002', pageSize: 1000 },
    { afterId: '004', pageSize: 1000 },
    { afterId: '005', pageSize: 1000 },
  ]);
});

test('returns empty array when first page is empty or null', async () => {
  const emptyResult = await paginatePostSlugs(async () => ({ data: [], error: null }));
  assert.deepEqual(emptyResult, []);

  const nullResult = await paginatePostSlugs(async () => ({ data: null, error: null }));
  assert.deepEqual(nullResult, []);
});

test('rejects on first-page error and mid-pagination error without returning partial slugs', async () => {
  await assert.rejects(
    () =>
      paginatePostSlugs(async () => ({
        data: null,
        error: { message: 'connection refused' },
      })),
    /Failed to fetch post slugs: connection refused/
  );

  let attempt = 0;
  await assert.rejects(
    () =>
      paginatePostSlugs(async () => {
        attempt += 1;
        if (attempt === 1) {
          return { data: [{ id: '001', slug: 'first-post' }], error: null };
        }
        return { data: null, error: { message: 'timeout mid-page' } };
      }, 1),
    /Failed to fetch post slugs: timeout mid-page/
  );
  assert.equal(attempt, 2);
});

test('throws when pagination cursor does not advance', async () => {
  let attempt = 0;
  await assert.rejects(
    () =>
      paginatePostSlugs(async () => {
        attempt += 1;
        return { data: [{ id: '001', slug: 'stuck-post' }], error: null };
      }, 1),
    /Pagination cursor did not advance past id 001/
  );
  assert.equal(attempt, 2);
});

test('rejects non-positive or non-integer pageSize', async () => {
  for (const invalidSize of [0, -1, 1.5, Number.NaN]) {
    await assert.rejects(
      () => paginatePostSlugs(async () => ({ data: [], error: null }), invalidSize),
      /Invalid pageSize/
    );
  }
});
