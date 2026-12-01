import type { IncomingMessage, ServerResponse } from 'node:http';

const BACKEND = 'http://127.0.0.1:8000';
const MAX_REQUEST = 65_536;
const MAX_RESPONSE = 2_000_000;
type Row = Record<string, unknown>;
type Options = { apiKey: string; port: number; fetchImpl?: typeof fetch; timeoutMs?: number };
type Route = { path: string; kind: string; method: 'GET' | 'POST'; dispatch?: boolean };
const UUID = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}';
const CALL_STATUSES = new Set(['submitting', 'dispatch_unknown', 'created', 'queued', 'scheduled', 'rescheduled', 'initiated', 'ringing', 'in-progress', 'call-disconnected', 'completed', 'no-answer', 'busy', 'failed', 'canceled', 'stopped', 'error', 'balance-low']);
const ORDER_KEYS = ['supplier_id', 'shop_name', 'owner_name', 'language', 'items', 'delivery_address', 'delivery_window', 'special_instructions', 'order_mode', 'max_total_inr', 'original_transcript', 'call_purpose'];
const BRIEF_KEYS = ['supplier_id', 'shop_name', 'owner_name', 'language', 'original_transcript'];
const VOICE_CALL_KEYS = ['shop_name', 'owner_name', 'language', 'original_transcript', 'expected_mode'];
const SUPPLIER_KEYS = ['name', 'phone', 'language', 'aliases'];
const OUTCOME_STATUSES = ['supplier_reported_confirmed', 'quote_only', 'needs_review', 'declined', 'pending', 'unavailable', 'simulation'];

function row(value: unknown): value is Row { return !!value && typeof value === 'object' && !Array.isArray(value); }
function text(value: unknown, max: number, empty = false): value is string { return typeof value === 'string' && (empty || !!value.trim()) && value.length <= max; }
function language(value: unknown) { return typeof value === 'string' && ['hi', 'en', 'kn'].includes(value); }
function mode(value: unknown) { return value === 'demo' || value === 'live'; }
function only(value: Row, allowed: string[]) { return Object.keys(value).every(key => allowed.includes(key)); }
function pick(value: Row, fields: string[]) { return Object.fromEntries(fields.filter(key => value[key] !== undefined).map(key => [key, value[key]])); }
function id(value: unknown): value is string { return text(value, 100) && /^[A-Za-z0-9_-]+$/.test(value); }
function decimal(value: unknown, max: number, places: number) {
  if (typeof value !== 'number' && typeof value !== 'string') return false;
  const raw = String(value), match = raw.length <= 80 ? raw.match(/^(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d{1,3}))?$/) : null;
  if (!match) return false;
  const n = Number(value), fraction = match[2] ?? '';
  const trailingZeros = ((match[1] + fraction).match(/0+$/)?.[0] ?? '').length;
  return Number.isFinite(n) && n > 0 && n <= max && fraction.length - Number(match[3] ?? 0) - trailingZeros <= places;
}
function supplierInput(value: unknown): value is Row {
  return row(value) && only(value, SUPPLIER_KEYS) && text(value.name, 150) && typeof value.phone === 'string' && /^\+[1-9]\d{7,14}$/.test(value.phone) && language(value.language ?? 'hi') && (value.aliases === undefined || (Array.isArray(value.aliases) && value.aliases.length <= 10 && value.aliases.every(alias => text(alias, 150))));
}
function orderInput(value: unknown): value is Row {
  return row(value) && only(value, ORDER_KEYS) && (value.call_purpose === undefined || value.call_purpose === 'order') && id(value.supplier_id) && text(value.shop_name, 150) && text(value.owner_name, 150) && language(value.language ?? 'hi') && Array.isArray(value.items) && value.items.length > 0 && value.items.length <= 30 && value.items.every(item => row(item) && only(item, ['name', 'quantity', 'unit']) && text(item.name, 150) && decimal(item.quantity, 100_000, 3) && text(item.unit, 40)) && text(value.delivery_address, 1000) && value.delivery_address.trim().length >= 3 && text(value.delivery_window, 200) && text(value.special_instructions ?? '', 1000, true) && (value.order_mode === undefined || value.order_mode === 'quote_only' || value.order_mode === 'place_order') && (value.max_total_inr == null || decimal(value.max_total_inr, 1_000_000, 2)) && (value.order_mode !== 'place_order' || value.max_total_inr != null) && text(value.original_transcript ?? '', 6000, true);
}
function briefInput(value: unknown): value is Row {
  return row(value) && only(value, BRIEF_KEYS) && (value.supplier_id == null || id(value.supplier_id)) && text(value.shop_name, 150) && text(value.owner_name, 150) && language(value.language ?? 'hi') && text(value.original_transcript, 6000);
}
function voiceCallInput(value: unknown): value is Row {
  return row(value) && only(value, VOICE_CALL_KEYS) && text(value.shop_name, 150) && text(value.owner_name, 150) && language(value.language) && text(value.original_transcript, 6000) && mode(value.expected_mode);
}
function conversation(value: Row) {
  return briefInput(pick(value, BRIEF_KEYS)) && id(value.supplier_id) && value.call_purpose === 'conversation' && Array.isArray(value.items) && value.items.length === 0 && value.delivery_address === '' && value.delivery_window === '' && value.special_instructions === '' && value.order_mode === 'quote_only' && value.max_total_inr === null;
}
function supplier(value: unknown) {
  if (!row(value) || !id(value.id)) throw new Error('Invalid supplier');
  const data = pick(value, SUPPLIER_KEYS);
  if (!supplierInput(data)) throw new Error('Invalid supplier');
  return { id: value.id, ...data, language: data.language ?? 'hi', aliases: data.aliases ?? [] };
}
function order(value: unknown) {
  if (!row(value) || !id(value.id) || !text(value.created_at, 80) || !text(value.readback, 20_000)) throw new Error('Invalid order');
  const data = pick(value, ORDER_KEYS);
  if (!(data.call_purpose === 'conversation' ? conversation(data) : orderInput(data))) throw new Error('Invalid order');
  const contact = supplier(value.supplier);
  if (contact.id !== data.supplier_id) throw new Error('Invalid destination');
  return { ...data, id: value.id, supplier: contact, created_at: value.created_at, readback: value.readback };
}
function proposal(value: unknown) {
  if (!row(value) || !text(value.transcript, 6000) || !language(value.language) || typeof value.ready_for_review !== 'boolean' || value.call_started !== false || !row(value.proposal)) throw new Error('Invalid proposal');
  const p = value.proposal;
  if ((p.supplier_id !== null && !id(p.supplier_id)) || !Array.isArray(p.items) || p.items.length > 30 || !p.items.every(item => row(item) && text(item.name, 160) && typeof item.quantity === 'number' && Number.isFinite(item.quantity) && item.quantity > 0 && text(item.unit, 40)) || (p.delivery_window !== null && !text(p.delivery_window, 300)) || !text(p.special_instructions, 1000, true) || (p.clarification !== null && !text(p.clarification, 500))) throw new Error('Invalid proposal');
  const ready = !!(p.supplier_id && p.items.length && !p.clarification);
  if (ready !== value.ready_for_review) throw new Error('Invalid review state');
  return { transcript: value.transcript, language: value.language, proposal: { supplier_id: p.supplier_id, items: p.items.map(item => pick(item, ['name', 'quantity', 'unit'])), delivery_window: p.delivery_window, special_instructions: p.special_instructions, clarification: p.clarification }, ready_for_review: ready, call_started: false };
}
function outcome(value: unknown) {
  if (!row(value) || typeof value.status !== 'string' || !OUTCOME_STATUSES.includes(value.status) || typeof value.source !== 'string' || !['transcript_assessment', 'none', 'simulation'].includes(value.source) || !Array.isArray(value.confirmed_items) || value.confirmed_items.length > 30 || !value.confirmed_items.every(item => row(item) && text(item.name, 150) && typeof item.quantity === 'string' && decimal(item.quantity, 100_000, 3) && text(item.unit, 40)) || (value.total_inr !== null && (typeof value.total_inr !== 'string' || !decimal(value.total_inr, 1_000_000, 2))) || (value.delivery_window !== null && !text(value.delivery_window, 200)) || !Array.isArray(value.evidence) || value.evidence.length > 8 || !value.evidence.every(item => row(item) && typeof item.kind === 'string' && ['acceptance', 'items', 'total', 'delivery', 'decline'].includes(item.kind) && (item.speaker === 'supplier' || item.speaker === 'assistant') && text(item.quote, 600)) || !text(value.reason, 150) || value.payment_verified !== false || value.delivery_verified !== false) throw new Error('Invalid assessed outcome');
  if (value.status === 'supplier_reported_confirmed' && (value.source !== 'transcript_assessment' || !value.confirmed_items.length || value.total_inr === null || value.delivery_window === null || !value.evidence.some(item => item.kind === 'acceptance' && item.speaker === 'supplier'))) throw new Error('Invalid acceptance evidence');
  return {
    status: value.status, source: value.source,
    confirmed_items: value.confirmed_items.map(item => pick(item, ['name', 'quantity', 'unit'])),
    total_inr: value.total_inr, delivery_window: value.delivery_window,
    evidence: value.evidence.map(item => pick(item, ['kind', 'speaker', 'quote'])),
    reason: value.reason, payment_verified: false, delivery_verified: false,
  };
}
function call(value: unknown) {
  if (!row(value) || !id(value.id) || !id(value.order_id) || !mode(value.mode) || typeof value.status !== 'string' || !CALL_STATUSES.has(value.status) || (value.purchase_status !== 'unverified' && value.purchase_status !== 'supplier_reported_confirmed') || (value.execution_id !== null && !id(value.execution_id)) || !text(value.created_at, 80) || !text(value.updated_at, 80)) throw new Error('Invalid call');
  if ((value.summary !== null && !text(value.summary, 20_000, true)) || (value.transcript !== null && !text(value.transcript, 150_000, true))) throw new Error('Invalid call outcome');
  const assessed = value.outcome === undefined ? undefined : outcome(value.outcome);
  if ((value.purchase_status === 'supplier_reported_confirmed') !== (assessed?.status === 'supplier_reported_confirmed') || (value.result_readback !== undefined && !text(value.result_readback, 2000))) throw new Error('Invalid result classification');
  if (value.purchase_status === 'supplier_reported_confirmed' && (value.mode !== 'live' || value.status !== 'completed')) throw new Error('Invalid confirmed call');
  return {
    ...pick(value, ['id', 'order_id', 'mode', 'status', 'execution_id', 'created_at', 'updated_at', 'summary', 'transcript']),
    purchase_status: value.purchase_status,
    ...(assessed ? { outcome: assessed } : {}),
    ...(value.result_readback !== undefined ? { result_readback: value.result_readback } : {}),
    error: value.error == null ? null : value.status === 'dispatch_unknown' || value.status === 'submitting' ? 'The call outcome is unresolved. Keep this order and check Bolna before any further action.' : 'The calling service could not complete the call. Review the saved status before taking further action.',
  };
}
function output(kind: string, value: unknown): unknown {
  if (kind === 'voice_call' || kind === 'voice_recovery') {
    if (!row(value) || !row(value.order) || value.order.call_purpose !== 'conversation') throw new Error('Invalid voice call');
    const savedOrder = order(value.order);
    const savedCall = kind === 'voice_recovery' && value.call === null ? null : call(value.call);
    if (savedCall && (!row(value.call) || value.call.order_id !== savedOrder.id)) throw new Error('Mismatched voice call');
    return { order: savedOrder, call: savedCall };
  }
  if (kind === 'status') {
    if (!row(value) || !mode(value.mode) || !row(value.calls) || !row(value.assistant) || !row(value.device_stt) || [value.calls.configured, value.assistant.configured, value.device_stt.configured].some(flag => typeof flag !== 'boolean')) throw new Error('Invalid capabilities');
    const defaultContact = value.calls.default_supplier;
    if (value.merchant_name !== undefined && !text(value.merchant_name, 150, true)) throw new Error('Invalid merchant name');
    if (value.calls.direct_context !== undefined && typeof value.calls.direct_context !== 'boolean') throw new Error('Invalid direct calling capability');
    if (defaultContact !== undefined && (!row(defaultContact) || typeof defaultContact.configured !== 'boolean' || (defaultContact.configured ? !id(defaultContact.id) || !text(defaultContact.name, 150) : defaultContact.id !== null || defaultContact.name !== null))) throw new Error('Invalid default supplier');
    return {
      mode: value.mode, calls_configured: value.calls.configured, assistant_configured: value.assistant.configured, transcription_configured: value.device_stt.configured,
      ...(value.merchant_name !== undefined ? { merchant_name: value.merchant_name } : {}),
      ...(value.calls.direct_context !== undefined ? { direct_context: value.calls.direct_context } : {}),
      ...(row(defaultContact) ? { default_supplier: pick(defaultContact, ['configured', 'id', 'name']) } : {}),
    };
  }
  if (kind === 'suppliers' || kind === 'calls') {
    if (!Array.isArray(value) || value.length > (kind === 'suppliers' ? 500 : 50)) throw new Error('Invalid list');
    return kind === 'suppliers' ? value.map(supplier) : value.map(call);
  }
  if (kind === 'supplier') return supplier(value);
  if (kind === 'proposal') return proposal(value);
  if (kind === 'order' || kind === 'brief') return order(value);
  return call(value);
}
function routeFor(path: string, method: string | undefined): Route | undefined {
  if (path === '/api/calling/status') return { path: '/v1/capabilities', kind: 'status', method: 'GET' };
  if (path === '/api/calling/suppliers') return { path: '/v1/suppliers', kind: method === 'POST' ? 'supplier' : 'suppliers', method: method === 'POST' ? 'POST' : 'GET' };
  if (path === '/api/calling/commands') return { path: '/v1/commands/text', kind: 'proposal', method: 'POST' };
  if (path === '/api/calling/orders') return { path: '/v1/orders', kind: 'order', method: 'POST' };
  if (path === '/api/calling/briefs') return { path: '/v1/call-briefs', kind: 'brief', method: 'POST' };
  if (path === '/api/calling/voice-calls') return { path: '/v1/voice-calls', kind: 'voice_call', method: 'POST', dispatch: true };
  const recovery = path.match(/^\/api\/calling\/voice-calls\/([A-Za-z0-9_-]{8,128})$/);
  if (recovery) return { path: `/v1/voice-calls/${recovery[1]}`, kind: 'voice_recovery', method: 'GET' };
  if (path === '/api/calling/calls') return { path: '/v1/calls', kind: 'calls', method: 'GET' };
  let match = path.match(new RegExp(`^/api/calling/orders/(${UUID})(/call)?$`));
  if (match) return { path: `/v1/orders/${match[1]}${match[2] ?? ''}`, kind: match[2] ? 'call' : 'order', method: match[2] ? 'POST' : 'GET', dispatch: !!match[2] };
  match = path.match(new RegExp(`^/api/calling/calls/(${UUID})(/refresh)?$`));
  if (match) return { path: `/v1/calls/${match[1]}${match[2] ?? ''}`, kind: 'call', method: match[2] ? 'POST' : 'GET' };
}
function json(res: ServerResponse, status: number, body: unknown) {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
  res.end(JSON.stringify(body));
}
async function readRequest(req: IncomingMessage) {
  const chunks: Buffer[] = []; let length = 0;
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk); length += bytes.length;
    if (length > MAX_REQUEST) { req.resume(); return null; }
    chunks.push(bytes);
  }
  return Buffer.concat(chunks);
}
async function readResponse(response: Response): Promise<unknown> {
  if (!response.body || Number(response.headers.get('content-length')) > MAX_RESPONSE || !response.headers.get('content-type')?.toLowerCase().includes('application/json')) { await response.body?.cancel(); throw new Error('Invalid response'); }
  const reader = response.body.getReader(), chunks: Uint8Array[] = []; let length = 0;
  try {
    while (true) {
      const { done, value } = await reader.read(); if (done) break;
      length += value.byteLength; if (length > MAX_RESPONSE) throw new Error('Response too large');
      chunks.push(value);
    }
  } catch (error) { await reader.cancel().catch(() => undefined); throw error; }
  finally { reader.releaseLock(); }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

/** A finite loopback-only bridge. No retries or provider credentials enter the browser. */
export function createCallingMiddleware({ apiKey, port, fetchImpl = globalThis.fetch, timeoutMs = 60_000 }: Options) {
  return function callingMiddleware(req: IncomingMessage, res: ServerResponse, next: (error?: unknown) => void) {
    const pathname = req.url?.split('?')[0] ?? '';
    if (!pathname.startsWith('/api/calling/')) return next();
    const route = routeFor(pathname, req.method);
    const fail = (status: number, detail: string, ambiguous = false) => json(res, status, { detail, ...(route?.dispatch ? { dispatch_unknown: ambiguous } : {}) });
    void handle().catch(() => fail(502, route?.dispatch ? 'The dispatch response is unresolved. Keep the same saved order and Idempotency-Key; do not create another order to retry.' : 'The local calling service could not complete this request.', !!route?.dispatch));
    async function handle() {
      const host = req.headers.host, origin = `http://${host}`;
      if (![ `127.0.0.1:${port}`, `localhost:${port}`, `[::1]:${port}` ].includes(host ?? '') || (req.headers.origin !== undefined && req.headers.origin !== origin) || req.headers['sec-fetch-site'] === 'cross-site' || (req.method === 'POST' && req.headers.origin !== origin)) return fail(403, 'Calling requests must come from the local dashboard.');
      if (!route) return fail(404, 'This calling route is not available.');
      if (req.method !== route.method) return fail(405, 'This request method is not supported.');
      if (req.url?.includes('?')) return fail(422, 'Calling routes do not accept query parameters.');
      if (!apiKey.trim()) return fail(503, 'The local connection is not configured. Set OPERATOR_API_KEY and restart the dashboard.');
      let payload: unknown, idempotencyKey: string | undefined;
      if (route.method === 'POST') {
        if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') return fail(415, 'Send the reviewed request as JSON.');
        if (Number(req.headers['content-length']) > MAX_REQUEST) return fail(413, 'The calling request is too large.');
        const bytes = await readRequest(req); if (!bytes) return fail(413, 'The calling request is too large.');
        try { payload = JSON.parse(bytes.toString('utf8')); } catch { return fail(400, 'The calling request is not valid JSON.'); }
        if (route.kind === 'supplier' && !supplierInput(payload)) return fail(422, 'Enter a supplier name, E.164 phone number, supported language and optional aliases.');
        if (route.kind === 'proposal' && (!row(payload) || !only(payload, ['text', 'language']) || !text(payload.text, 6000) || !language(payload.language ?? 'hi'))) return fail(422, 'Enter a supply request of up to 6,000 characters in Hindi, English or Kannada.');
        if (route.kind === 'order' && !orderInput(payload)) return fail(422, 'Review the supplier, exact items and units, shop, owner, delivery details and order budget.');
        if (route.kind === 'brief' && !briefInput(payload)) return fail(422, 'Review the supplier, shop, owner and exact conversation request.');
        if (route.kind === 'voice_call' && !voiceCallInput(payload)) return fail(422, 'Provide the exact spoken request, language, shop, owner and calling mode.');
        if ((route.kind === 'order' || route.kind === 'brief') && req.headers['idempotency-key'] !== undefined) {
          const key = req.headers['idempotency-key'];
          if (typeof key !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$/.test(key)) return fail(422, 'Use the saved draft Idempotency-Key.');
          idempotencyKey = key;
        }
        if (route.dispatch) {
          const key = req.headers['idempotency-key'];
          if (typeof key !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$/.test(key)) return fail(422, 'The saved Idempotency-Key is required.');
          if (route.kind === 'voice_call' && !/^[A-Za-z0-9_-]{8,128}$/.test(key)) return fail(422, 'Use a recoverable voice request key containing letters, numbers, underscores or hyphens.');
          if (route.kind !== 'voice_call' && (!row(payload) || !only(payload, ['confirmed', 'expected_mode']) || payload.confirmed !== true || (payload.expected_mode !== undefined && !mode(payload.expected_mode)))) return fail(422, 'Explicit confirmation, the reviewed mode and saved Idempotency-Key are required.');
          idempotencyKey = key;
        } else if (route.kind === 'call' && (!row(payload) || Object.keys(payload).length)) return fail(422, 'Refreshing a saved call requires an empty JSON object.');
      }
      const controller = new AbortController(), timer = setTimeout(() => controller.abort(), timeoutMs);
      const disconnect = () => { if (!res.writableEnded) controller.abort(); };
      res.once('close', disconnect);
      try {
        const upstream = await fetchImpl(BACKEND + route.path, { method: route.method, headers: { Authorization: `Bearer ${apiKey.trim()}`, ...(route.method === 'POST' ? { 'Content-Type': 'application/json' } : {}), ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}) }, ...(route.method === 'POST' ? { body: JSON.stringify(payload) } : {}), signal: controller.signal, redirect: 'error' });
        if (!upstream.ok) {
          await upstream.body?.cancel();
          if ([401, 403].includes(upstream.status)) return fail(503, 'The local backend rejected the connection. Check the device key configuration.');
          if (upstream.status === 404) return fail(404, 'The saved supplier, order or call was not found.');
          if (upstream.status === 409) return fail(409, 'This saved request conflicts with existing call state. Keep its order and key; inspect the existing call before continuing.');
          if (upstream.status === 422) return fail(422, 'The backend rejected the reviewed fields. Check the supplier, items, delivery details and confirmation.');
          if (upstream.status === 429) return fail(429, 'The calling service is at its usage limit. Keep the saved request.');
          return fail(upstream.status === 504 ? 504 : 502, route.dispatch ? 'The dispatch outcome is unresolved. Keep the same order and Idempotency-Key and inspect its saved call; do not create another draft.' : 'The calling service could not complete the request. Check backend configuration and provider access.', !!route.dispatch);
        }
        const result = output(route.kind, await readResponse(upstream));
        if (route.kind === 'voice_call' && row(result) && row(result.order) && row(result.call) && row(payload) && (result.order.original_transcript !== payload.original_transcript || result.call.mode !== payload.expected_mode)) throw new Error('Changed original request');
        return json(res, route.kind === 'supplier' || route.kind === 'brief' || (route.kind === 'order' && route.method === 'POST') ? 201 : 200, result);
      } catch {
        return fail(controller.signal.aborted ? 504 : 502, route.dispatch ? 'The dispatch outcome is unresolved. Keep the same order and Idempotency-Key and inspect its saved call; do not create another draft.' : controller.signal.aborted ? 'The local calling service timed out. The saved call state has not been reset.' : 'Cannot read a valid response from the local backend. Check that Operator OS is running on 127.0.0.1:8000.', !!route.dispatch);
      } finally { clearTimeout(timer); res.off('close', disconnect); }
    }
  };
}
