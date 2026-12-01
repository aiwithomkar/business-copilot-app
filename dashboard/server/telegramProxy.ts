import type { IncomingMessage, ServerResponse } from 'node:http';
import { CAMPAIGN_KEY, campaignResult } from '../src/telegramCampaign';

type Options = { apiKey: string; port: number; fetchImpl?: typeof fetch; timeoutMs?: number };
const PREFIX = '/api/telegram/voice-campaigns';
const BACKEND = 'http://127.0.0.1:8000/v1/telegram/voice-campaigns';
const MAX_REQUEST = 16_000, MAX_RESPONSE = 40_000;

function json(res: ServerResponse, status: number, body: unknown) {
  if (!res.destroyed && !res.writableEnded) { res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }); res.end(JSON.stringify(body)); }
}
async function readRequest(req: IncomingMessage) {
  const chunks: Buffer[] = []; let size = 0;
  for await (const chunk of req) { const bytes = Buffer.from(chunk); size += bytes.length; if (size > MAX_REQUEST) return null; chunks.push(bytes); }
  return Buffer.concat(chunks);
}
async function readResponse(response: Response): Promise<unknown> {
  if (!response.body || Number(response.headers.get('content-length')) > MAX_RESPONSE || !response.headers.get('content-type')?.toLowerCase().includes('application/json')) { await response.body?.cancel(); throw new Error('Invalid response'); }
  const reader = response.body.getReader(), chunks: Uint8Array[] = []; let size = 0;
  try { while (true) { const { done, value } = await reader.read(); if (done) break; size += value.byteLength; if (size > MAX_RESPONSE) throw new Error('Response too large'); chunks.push(value); } }
  catch (e) { await reader.cancel().catch(() => undefined); throw e; }
  finally { reader.releaseLock(); }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

/** Only two local campaign routes are exposed. Dispatch is never retried here. */
export function createTelegramMiddleware({ apiKey, port, fetchImpl = globalThis.fetch, timeoutMs = 60_000 }: Options) {
  return function telegramMiddleware(req: IncomingMessage, res: ServerResponse, next: (error?: unknown) => void) {
    const path = req.url?.split('?')[0] ?? '';
    if (!path.startsWith('/api/telegram/')) return next();
    const dispatch = path === PREFIX;
    const keyFromPath = path.startsWith(PREFIX + '/') ? path.slice(PREFIX.length + 1) : '';
    const fail = (status: number, detail: string, unresolved = false, notDispatched = false) => json(res, status, { detail, ...(dispatch ? { dispatch_unknown: unresolved, ...(notDispatched ? { not_dispatched: true } : {}) } : {}) });
    const preflight = (status: number, detail: string) => fail(status, detail, false, true);
    void handle().catch(() => fail(502, 'Campaign delivery is unresolved. Check delivery before requesting another send.', dispatch));
    async function handle() {
      const host = req.headers.host, origin = `http://${host}`;
      if (![`127.0.0.1:${port}`, `localhost:${port}`, `[::1]:${port}`].includes(host ?? '') || (req.headers.origin !== undefined && req.headers.origin !== origin) || req.headers['sec-fetch-site'] === 'cross-site' || (req.method === 'POST' && req.headers.origin !== origin)) return preflight(403, 'Campaign requests must come from the local dashboard.');
      if (!dispatch && !CAMPAIGN_KEY.test(keyFromPath)) return preflight(404, 'This campaign route is not available.');
      if (req.method !== (dispatch ? 'POST' : 'GET')) return preflight(405, 'This request method is not supported.');
      if (req.url?.includes('?')) return preflight(422, 'Campaign routes do not accept query parameters.');
      if (!apiKey.trim()) return preflight(503, 'The local connection is not configured. Restart the dashboard after setting OPERATOR_API_KEY.');
      let key = keyFromPath, payload: { original_transcript: string; language: string; confirmed: true } | undefined;
      if (dispatch) {
        const supplied = req.headers['idempotency-key'];
        if (typeof supplied !== 'string' || !CAMPAIGN_KEY.test(supplied)) return preflight(422, 'Use the saved campaign request key.');
        key = supplied;
        if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') return preflight(415, 'Send the campaign request as JSON.');
        if (Number(req.headers['content-length']) > MAX_REQUEST) return preflight(413, 'The campaign request is too long.');
        const bytes = await readRequest(req); if (!bytes) return preflight(413, 'The campaign request is too long.');
        let raw;
        try { raw = JSON.parse(bytes.toString('utf8')); } catch { return preflight(400, 'The campaign request is not valid JSON.'); }
        if (!raw || typeof raw !== 'object' || Array.isArray(raw) || Object.keys(raw).some(k => !['original_transcript', 'language', 'confirmed'].includes(k)) || typeof raw.original_transcript !== 'string' || !raw.original_transcript.trim() || raw.original_transcript.length > 2000 || !['en', 'hi', 'kn'].includes(raw.language) || raw.confirmed !== true) return preflight(422, 'Provide your exact campaign request in Hindi, English or Kannada.');
        payload = { original_transcript: raw.original_transcript, language: raw.language, confirmed: true };
      }
      const controller = new AbortController(), timer = setTimeout(() => controller.abort(), timeoutMs);
      const disconnect = () => { if (!res.writableEnded) controller.abort(); }; res.once('close', disconnect);
      try {
        const upstream = await fetchImpl(BACKEND + (dispatch ? '' : '/' + key), { method: dispatch ? 'POST' : 'GET', headers: { Authorization: `Bearer ${apiKey.trim()}`, ...(dispatch ? { 'Content-Type': 'application/json', 'Idempotency-Key': key } : {}) }, ...(dispatch ? { body: JSON.stringify(payload) } : {}), signal: controller.signal, redirect: 'error' });
        if (!upstream.ok) {
          await upstream.body?.cancel();
          if ([401, 403].includes(upstream.status)) return fail(503, 'The local backend rejected the connection. Check the device key configuration.');
          if (upstream.status === 404) return fail(404, 'No saved campaign was found for this request. Check again before making a new send request.');
          if (upstream.status === 409) return fail(409, 'This request key belongs to another campaign. Check the saved campaign before sending again.');
          if (upstream.status === 422) return fail(422, 'The campaign request was rejected. Check the exact product, prices and discount.', false, true);
          return fail(upstream.status === 504 ? 504 : 502, 'Campaign delivery is unresolved. Check delivery before requesting another send.', dispatch);
        }
        const result = campaignResult(await readResponse(upstream), key);
        if (!result || (payload && result.language !== payload.language)) throw new Error('Invalid response');
        return json(res, 200, result);
      } catch { return fail(controller.signal.aborted ? 504 : 502, 'Campaign delivery is unresolved. Check delivery before requesting another send.', dispatch); }
      finally { clearTimeout(timer); res.off('close', disconnect); }
    }
  };
}
