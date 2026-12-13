import { afterEach, expect, test, vi } from 'vitest';
import { api } from './api';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

test('model request remains pending past ordinary timeout and aborts at its own deadline', async () => {
  vi.useFakeTimers();
  vi.stubGlobal('window', { setTimeout, clearTimeout });
  vi.stubGlobal('fetch', (_: string, options: RequestInit) => new Promise((_, reject) => {
    options.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
  }));
  let result: unknown;
  const pending = api('/settings/test-model', { method: 'POST', timeoutMs: 90000 }).then(
    value => { result = value; }, error => { result = error; });
  await vi.advanceTimersByTimeAsync(16000);
  expect(result).toBeUndefined();
  await vi.advanceTimersByTimeAsync(74000);
  await pending;
  expect(result).toBeInstanceOf(Error);
});
