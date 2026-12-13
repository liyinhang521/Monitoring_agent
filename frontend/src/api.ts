import { useCallback, useEffect, useRef, useState } from 'react';

export class ApiError extends Error { constructor(message: string, public status: number) { super(message); } }
export async function api<T>(path: string, options: RequestInit & { timeoutMs?: number } = {}): Promise<T> {
  const { timeoutMs = 15000, ...request } = options;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  const abort = () => controller.abort();
  options.signal?.addEventListener('abort', abort, { once: true });
  try {
    const response = await fetch(`/api${path}`, { ...request, credentials: 'include', signal: controller.signal, headers: { ...(request.body ? { 'Content-Type': 'application/json' } : {}), ...request.headers } });
    const body = response.status === 204 ? null : await response.json().catch(() => null);
    if (!response.ok) {
      if (response.status === 401 && !['/login', '/setup', '/me'].includes(path)) window.dispatchEvent(new Event('session-expired'));
      const detail = body?.detail;
      throw new ApiError(typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map((d: { msg?: string }) => d.msg).filter(Boolean).join('；') : `请求未完成（HTTP ${response.status}）`, response.status);
    }
    return body as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error instanceof Error && error.name === 'AbortError') throw new Error('请求超时或已取消，请检查中台连接后重试。');
    throw new Error('无法连接中台，请检查服务是否运行及网络连接。');
  } finally { window.clearTimeout(timer); options.signal?.removeEventListener('abort', abort); }
}
export const post = <T,>(path: string, body?: unknown) => api<T>(path, { method: 'POST', body: JSON.stringify(body ?? {}) });
export const put = <T,>(path: string, body: unknown) => api<T>(path, { method: 'PUT', body: JSON.stringify(body) });
export const del = <T,>(path: string) => api<T>(path, { method: 'DELETE', body: '{}' });
export function usePoll<T>(path: string, interval = 2000) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [updated, setUpdated] = useState<Date>();
  const [version, setVersion] = useState(0);
  const lastPath = useRef(path);
  const refresh = useCallback(() => { setLoading(true); setVersion(v => v + 1); }, []);
  useEffect(() => {
    let active = true; let timer = 0; const controller = new AbortController();
    if (lastPath.current !== path) { setData(undefined); setLoading(true); lastPath.current = path; }
    setError('');
    const load = async () => {
      if (!active) return;
      if (document.visibilityState === 'hidden') { timer = window.setTimeout(load, interval); return; }
      let unauthorized = false;
      try { const value = await api<T>(path, { signal: controller.signal }); if (active) { setData(value); setError(''); setUpdated(new Date()); } }
      catch (e) { unauthorized = e instanceof ApiError && e.status === 401; if (active) setError(e instanceof Error ? e.message : '读取失败'); }
      finally { if (active) { setLoading(false); if (!unauthorized) timer = window.setTimeout(load, interval); } }
    };
    void load();
    return () => { active = false; controller.abort(); window.clearTimeout(timer); };
  }, [path, interval, version]);
  const changed = lastPath.current !== path;
  return { data: changed ? undefined : data, error: changed ? '' : error, loading: changed || loading, updated: changed ? undefined : updated, refresh };
}
