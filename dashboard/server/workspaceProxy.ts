import type { IncomingMessage, ServerResponse } from 'node:http';
const MAX_BYTES = 5_000_000;
type Options = { apiKey: string; port: number; fetchImpl?: typeof fetch; timeoutMs?: number };
function reply(res: ServerResponse, status: number, body: unknown) {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
  res.end(JSON.stringify(body));
}
async function readResponse(response: Response) {
  if (!response.body || Number(response.headers.get('content-length')) > MAX_BYTES) throw new Error('Oversized response');
  const reader = response.body.getReader(); const chunks: Uint8Array[] = []; let size = 0;
  try {
    for (;;) { const { done, value } = await reader.read(); if (done) break; size += value.byteLength; if (size > MAX_BYTES) throw new Error('Oversized response'); chunks.push(value); }
    return JSON.parse(Buffer.concat(chunks).toString('utf8')) as Record<string, unknown>;
  } catch (error) { await reader.cancel().catch(() => undefined); throw error; }
  finally { reader.releaseLock(); }
}
/** The browser never receives the backend key or an arbitrary upstream URL. */
export function createWorkspaceMiddleware({ apiKey, port, fetchImpl = fetch, timeoutMs = 30000 }: Options) {
  return (req: IncomingMessage, res: ServerResponse, next: (error?: unknown) => void) => {
    if (!req.url?.startsWith('/api/workspace')) return next();
    void handle().catch(() => reply(res, 503, { detail: 'Cannot reach the local database service. Start the Operator OS backend on 127.0.0.1:8000.' }));
    async function handle() {
      const routes: Record<string, string[]> = { '/api/workspace': ['GET', 'PUT'], '/api/workspace/import': ['POST'] };
      const methods = routes[req.url!];
      if (!methods) return reply(res, 404, { detail: 'Unknown workspace route.' });
      if (!methods.includes(req.method || '')) return reply(res, 405, { detail: 'Unsupported request method.' });
      if (![ `127.0.0.1:${port}`, `localhost:${port}`, `[::1]:${port}` ].includes(req.headers.host || '')) return reply(res, 403, { detail: 'Open the local dashboard.' });
      const expectedOrigin = `http://${req.headers.host}`;
      const writes = req.method !== 'GET';
      if ((req.headers.origin && req.headers.origin !== expectedOrigin) || req.headers['sec-fetch-site'] === 'cross-site' || (writes && req.headers.origin !== expectedOrigin)) return reply(res, 403, { detail: 'Use the local dashboard for workspace changes.' });
      if (!apiKey.trim()) return reply(res, 503, { detail: 'Configure OPERATOR_API_KEY in the backend environment and restart the dashboard.' });
      let body: Buffer | undefined;
      if (writes) {
        if (req.headers['content-type']?.split(';')[0].trim() !== 'application/json') return reply(res, 415, { detail: 'Send JSON.' });
        if (Number(req.headers['content-length']) > MAX_BYTES) return reply(res, 413, { detail: 'Workspace is too large.' });
        const chunks: Buffer[] = []; let size = 0;
        for await (const chunk of req.iterator({ destroyOnReturn: false })) { const bytes = Buffer.from(chunk); size += bytes.length; if (size > MAX_BYTES) { req.resume(); return reply(res, 413, { detail: 'Workspace is too large.' }); } chunks.push(bytes); }
        body = Buffer.concat(chunks);
        try { JSON.parse(body.toString('utf8')); } catch { return reply(res, 400, { detail: 'Invalid JSON.' }); }
      }
      const controller = new AbortController(); const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const suffix = '/workspace' + req.url!.slice('/api/workspace'.length);
        const response = await fetchImpl(`http://127.0.0.1:8000/v1/dashboard${suffix}`, { method: req.method, headers: { Authorization: `Bearer ${apiKey.trim()}`, ...(body ? { 'Content-Type': 'application/json' } : {}) }, body, signal: controller.signal, redirect: 'error' });
        if (!response.ok) { await response.body?.cancel(); return reply(res, [400, 409, 413, 422, 429, 503, 504].includes(response.status) ? response.status : 502, { detail: response.status === 409 ? 'Workspace changed. Reload before saving.' : 'The database could not complete the request.' }); }
        const result = await readResponse(response);
        if (suffix.startsWith('/workspace')) {
          const { workspace, revision, initialized, database_provider, updated_at, data_source } = result;
          return reply(res, response.status, { workspace, revision, initialized, database_provider, updated_at, data_source });
        }
        return reply(res, response.status, result);
      } finally { clearTimeout(timer); }
    }
  };
}
