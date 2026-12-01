import type { IncomingMessage, ServerResponse } from 'node:http';

const BACKEND = 'http://127.0.0.1:8000';
const MAX_BODY_BYTES = 16_384;
const MAX_AUDIO_BYTES = 24_000 * 2 * 180 + 4_096;
type Fetch = typeof globalThis.fetch;
type Options = { apiKey: string; port: number; fetchImpl?: Fetch; timeoutMs?: number };
type Next = (error?: unknown) => void;

function reply(res: ServerResponse, status: number, detail: string) {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
  res.end(JSON.stringify({ detail }));
}

function permittedHost(host: string | undefined, port: number) {
  return host === `127.0.0.1:${port}` || host === `localhost:${port}` || host === `[::1]:${port}`;
}

async function readBody(req: IncomingMessage, limit = MAX_BODY_BYTES): Promise<Buffer | null> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    size += bytes.byteLength;
    if (size > limit) { req.resume(); return null; }
    chunks.push(bytes);
  }
  return Buffer.concat(chunks);
}

async function boundedAudio(response: Response) {
  if (!response.body || Number(response.headers.get('content-length')) > MAX_AUDIO_BYTES) throw new Error('Invalid audio size');
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_AUDIO_BYTES) throw new Error('Invalid audio size');
      chunks.push(value);
    }
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    throw error;
  } finally {
    reader.releaseLock();
  }
  const bytes = Buffer.concat(chunks);
  if (bytes.length < 44 || bytes.toString('ascii', 0, 4) !== 'RIFF' || bytes.toString('ascii', 8, 12) !== 'WAVE') throw new Error('Invalid WAV');
  return bytes;
}

/** Only the local Vite server sees the device key; never import this into src/. */
function createLegacySpeechMiddleware({ apiKey, port, fetchImpl = globalThis.fetch, timeoutMs = 105_000 }: Options) {
  return function speechMiddleware(req: IncomingMessage, res: ServerResponse, next: Next) {
    const route = req.url?.split('?')[0];
    if (route !== '/api/speech' && route !== '/api/speech/status') return next();
    void handle().catch(() => reply(res, 502, 'The local speech service could not complete this request. Please try again.'));

    async function handle() {
      if (!permittedHost(req.headers.host, port)) return reply(res, 403, 'Speech is available only through the local dashboard.');
      const expectedOrigin = `http://${req.headers.host}`;
      if ((req.headers.origin && req.headers.origin !== expectedOrigin) || req.headers['sec-fetch-site'] === 'cross-site') return reply(res, 403, 'Open the local dashboard to generate speech.');
      const isSpeech = route === '/api/speech';
      if (req.method !== (isSpeech ? 'POST' : 'GET')) return reply(res, 405, 'This request method is not supported.');
      if (isSpeech && req.headers.origin !== expectedOrigin) return reply(res, 403, 'Speech requests must come from the local dashboard.');
      if (!apiKey.trim()) return reply(res, 503, 'The local speech connection is not configured. Set OPERATOR_API_KEY in the backend .env, then restart the dashboard.');

      let payload: { text: string; language: string } | undefined;
      if (isSpeech) {
        if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') return reply(res, 415, 'Send speech text as JSON.');
        if (Number(req.headers['content-length']) > MAX_BODY_BYTES) return reply(res, 413, 'Speech text must be no longer than 2,000 characters.');
        const raw = await readBody(req);
        if (!raw) return reply(res, 413, 'Speech text must be no longer than 2,000 characters.');
        let body: unknown;
        try { body = JSON.parse(raw.toString('utf8')); } catch { return reply(res, 400, 'The speech request is not valid JSON.'); }
        if (!body || typeof body !== 'object' || Array.isArray(body)) return reply(res, 422, 'Enter some text and select a supported language.');
        const value = body as Record<string, unknown>;
        if (Object.keys(value).some(key => key !== 'text' && key !== 'language') || typeof value.text !== 'string' || !value.text.trim() || value.text.length > 2000 || typeof value.language !== 'string' || !['en', 'hi', 'kn'].includes(value.language)) return reply(res, 422, 'Enter 1–2,000 characters and select English, Hindi, or Kannada.');
        payload = { text: value.text.trim(), language: String(value.language) };
      }

      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      const disconnect = () => { if (!res.writableEnded) controller.abort(); };
      res.once('close', disconnect);
      try {
        const upstream = await fetchImpl(BACKEND + (isSpeech ? '/v1/speech/synthesize' : '/v1/capabilities'), {
          method: isSpeech ? 'POST' : 'GET',
          headers: { Authorization: `Bearer ${apiKey.trim()}`, ...(isSpeech ? { 'Content-Type': 'application/json' } : {}) },
          ...(payload ? { body: JSON.stringify(payload) } : {}),
          signal: controller.signal,
          redirect: 'error',
        });
        if (!upstream.ok) {
          await upstream.body?.cancel();
          if (upstream.status === 401 || upstream.status === 403) return reply(res, 503, 'The local speech connection was rejected. Check that the dashboard and backend use the same OPERATOR_API_KEY.');
          if (upstream.status === 422) return reply(res, 422, 'Enter 1–2,000 characters in a supported language.');
          if (upstream.status === 504) return reply(res, 504, 'OpenAI speech generation timed out. Please try again.');
          if (upstream.status === 429) return reply(res, 429, 'Speech is at its usage limit. Please try again later.');
          return reply(res, 502, 'OpenAI could not generate speech. Check the backend’s OpenAI configuration, model access, and API balance.');
        }
        if (res.destroyed) return;
        if (!isSpeech) {
          const body = await boundedJson(upstream) as { device_tts?: Record<string, unknown>; device_stt?: Record<string, unknown>; assistant?: Record<string, unknown> };
          const tts = body?.device_tts;
          if (!tts || typeof tts.configured !== 'boolean' || typeof tts.model !== 'string' || typeof tts.voice !== 'string' || tts.provider !== 'openai') return reply(res, 502, 'The local backend did not return its speech configuration.');
          res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
          const result: Record<string, unknown> = { configured: tts.configured, provider: 'openai', model: tts.model, voice: tts.voice };
          if (body.device_stt !== undefined || body.assistant !== undefined) {
            const transcription = body.device_stt?.provider === 'openai' && body.device_stt?.configured === true;
            const answering = body.assistant?.provider === 'openai' && body.assistant?.configured === true;
            result.configured = tts.configured && transcription && answering;
            result.transcription_configured = transcription;
            result.assistant_configured = answering;
          }
          res.end(JSON.stringify(result));
          return;
        }
        if (upstream.headers.get('content-type')?.split(';')[0].trim() !== 'audio/wav') {
          await upstream.body?.cancel();
          return reply(res, 502, 'The speech service returned no playable audio. Please try again.');
        }
        let bytes: Buffer;
        try { bytes = await boundedAudio(upstream); }
        catch {
          if (controller.signal.aborted) throw new Error('Timed out');
          return reply(res, 502, 'The speech service returned no playable audio. Please try again.');
        }
        if (res.destroyed) return;
        res.writeHead(200, { 'Content-Type': 'audio/wav', 'Content-Length': bytes.byteLength, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
        res.end(bytes);
      } catch {
        if (res.destroyed) return;
        if (controller.signal.aborted) reply(res, 504, 'Speech generation timed out. Please try again.');
        else reply(res, 503, 'Cannot reach the local speech backend. Start the Operator OS server on 127.0.0.1:8000, then try again.');
      } finally {
        clearTimeout(timer);
        res.off('close', disconnect);
      }
    }
  };
}

const MAX_UPLOAD_BYTES = 4_000_000;
const MAX_ASK_BYTES = 64_000;
const LANGUAGES = ['en', 'hi', 'kn'];
const TOPICS = ['overview', 'sales', 'profit', 'inventory', 'orders', 'receivables', 'payables', 'bank_balance', 'greeting', 'supplier_call', 'telegram_campaign', 'unsupported_action', 'unsupported'];
type JsonRecord = Record<string, unknown>;
function record(value: unknown): value is JsonRecord { return Boolean(value) && typeof value === 'object' && !Array.isArray(value); }
function keys(value: JsonRecord, expected: string[]) { return Object.keys(value).length === expected.length && expected.every(key => Object.hasOwn(value, key)); }
function shortText(value: unknown, maximum: number, empty = false): value is string { return typeof value === 'string' && value.length <= maximum && (empty || Boolean(value.trim())); }
function language(value: unknown): value is string { return typeof value === 'string' && LANGUAGES.includes(value); }
function date(value: unknown): value is string {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(value + 'T00:00:00Z');
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}
function number(value: unknown, signed = false) { return typeof value === 'number' && Number.isFinite(value) && Math.abs(value) <= 1e12 && (signed || value >= 0); }
function count(value: unknown) { return number(value) && Number.isSafeInteger(value) && (value as number) <= 1_000_000; }
function quantity(value: unknown) { return number(value) && (value as number) <= 1_000_000_000; }
const PERIOD_NUMBERS = ['revenue', 'cogs', 'gross_profit', 'gross_margin_percent', 'expenses', 'net_profit', 'order_count', 'completed_orders', 'pending_orders', 'cancelled_orders', 'units_sold', 'average_basket', 'credit_sales', 'collected_revenue'];
function validPeriod(value: unknown) {
  if (!record(value) || !keys(value, ['start', 'end', ...PERIOD_NUMBERS]) || !date(value.start) || !date(value.end) || value.start > value.end) return false;
  return PERIOD_NUMBERS.every(key => {
    if (key.endsWith('_orders') || key === 'order_count') return count(value[key]);
    if (key === 'units_sold') return quantity(value[key]);
    if (key === 'gross_margin_percent') return typeof value[key] === 'number' && Number.isFinite(value[key]) && value[key] >= -1e16 && value[key] <= 100;
    return number(value[key], ['gross_profit', 'net_profit'].includes(key));
  });
}
function validSnapshot(value: unknown) {
  if (!record(value) || !keys(value, ['version', 'source', 'has_local_edits', 'currency', 'timezone', 'generated_at', 'current_date', 'report_date', 'selected_period', 'store_name', 'owner_name', 'periods', 'inventory', 'balances'])) return false;
  if (value.version !== 1 || !['database', 'browser_import', 'sample_browser'].includes(String(value.source)) || typeof value.has_local_edits !== 'boolean' || value.currency !== 'INR' || value.timezone !== 'Asia/Kolkata') return false;
  if (!shortText(value.generated_at, 40) || !/^\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})$/.test(value.generated_at) || !Number.isFinite(Date.parse(value.generated_at)) || !date(value.current_date) || !date(value.report_date)) return false;
  if (typeof value.selected_period !== 'string' || !['today', 'week', 'month'].includes(value.selected_period) || !shortText(value.store_name, 120) || !shortText(value.owner_name, 80, true)) return false;
  if (!record(value.periods) || !keys(value.periods, ['today', 'week', 'month']) || !Object.values(value.periods).every(validPeriod)) return false;
  const inventory = value.inventory;
  const names = ['product_count', 'total_units', 'cost_value', 'retail_value', 'low_stock_count', 'out_of_stock_count', 'expiring_count', 'expired_count'];
  if (!record(inventory) || !keys(inventory, [...names, 'products', 'products_truncated']) || typeof inventory.products_truncated !== 'boolean' || !names.every(key => key.endsWith('_count') ? count(inventory[key]) : key === 'total_units' ? quantity(inventory[key]) : number(inventory[key])) || !Array.isArray(inventory.products) || inventory.products.length > 100) return false;
  if (!inventory.products.every(product => record(product) && keys(product, ['id', 'name', 'unit', 'stock', 'reorder_point', 'expiry_date']) && shortText(product.id, 80) && shortText(product.name, 120) && shortText(product.unit, 40) && quantity(product.stock) && quantity(product.reorder_point) && (product.expiry_date === null || date(product.expiry_date)))) return false;
  return record(value.balances) && keys(value.balances, ['customer_credit_outstanding', 'supplier_payables']) && Object.values(value.balances).every(item => number(item));
}
function inputWav(bytes: Buffer) {
  if (bytes.length < 44 || bytes.toString('ascii', 0, 4) !== 'RIFF' || bytes.toString('ascii', 8, 12) !== 'WAVE' || bytes.readUInt32LE(4) + 8 !== bytes.length) return false;
  let offset = 12; let format = false; let frames = false;
  while (offset + 8 <= bytes.length) {
    const kind = bytes.toString('ascii', offset, offset + 4);
    const length = bytes.readUInt32LE(offset + 4);
    const start = offset + 8;
    if (start + length > bytes.length) return false;
    if (kind === 'fmt ') {
      if (format || length < 16 || bytes.readUInt16LE(start) !== 1 || bytes.readUInt16LE(start + 2) !== 1 || bytes.readUInt32LE(start + 4) !== 16000 || bytes.readUInt32LE(start + 8) !== 32000 || bytes.readUInt16LE(start + 12) !== 2 || bytes.readUInt16LE(start + 14) !== 16) return false;
      format = true;
    } else if (kind === 'data') {
      if (frames || !length || length % 2) return false;
      frames = true;
    }
    offset = start + length + length % 2;
  }
  return format && frames && offset === bytes.length;
}
async function boundedJson(response: Response): Promise<unknown> {
  if (!response.body || Number(response.headers.get('content-length')) > MAX_ASK_BYTES) {
    await response.body?.cancel();
    throw new Error('Invalid response size');
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let length = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.byteLength;
      if (length > MAX_ASK_BYTES) throw new Error('Invalid response size');
      chunks.push(value);
    }
  } catch (error) { await reader.cancel().catch(() => undefined); throw error; }
  finally { reader.releaseLock(); }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}
function jsonReply(res: ServerResponse, body: unknown) {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
  res.end(JSON.stringify(body));
}

/** Local, same-origin voice bridge; browser code never receives backend credentials. */
export function createSpeechMiddleware(options: Options) {
  const legacy = createLegacySpeechMiddleware(options);
  const { apiKey, port, fetchImpl = globalThis.fetch, timeoutMs = 105_000 } = options;
  return function voiceMiddleware(req: IncomingMessage, res: ServerResponse, next: Next) {
    const route = req.url?.split('?')[0];
    if (route !== '/api/speech/transcribe' && route !== '/api/dashboard/ask') return legacy(req, res, next);
    void handle().catch(() => reply(res, 502, 'The local voice service could not complete this request. Please try again.'));
    async function handle() {
      const origin = `http://${req.headers.host}`;
      if (!permittedHost(req.headers.host, port) || req.headers.origin !== origin || req.headers['sec-fetch-site'] === 'cross-site') return reply(res, 403, 'Voice requests must come from the local dashboard.');
      if (req.method !== 'POST') return reply(res, 405, 'This request method is not supported.');
      if (!apiKey.trim()) return reply(res, 503, 'The local voice connection is not configured. Restart the dashboard after configuring OPERATOR_API_KEY.');
      const transcribe = route === '/api/speech/transcribe';
      const type = transcribe ? 'audio/wav' : 'application/json';
      if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== type) return reply(res, 415, transcribe ? 'Send the recording as audio/wav.' : 'Send the dashboard question as JSON.');
      const limit = transcribe ? MAX_UPLOAD_BYTES : MAX_ASK_BYTES;
      const tooLarge = transcribe ? 'Record a shorter message; audio must be no larger than 4 MB.' : 'The question and dashboard snapshot are too large.';
      if (Number(req.headers['content-length']) > limit) return reply(res, 413, tooLarge);
      const raw = await readBody(req, limit);
      if (!raw) return reply(res, 413, tooLarge);
      let payload: string | Uint8Array;
      let path = '/v1/dashboard/ask';
      let originalTranscript = '';
      let answerMode = 'ask';
      if (transcribe) {
        const query = new URL(req.url!, origin).searchParams;
        const selected = query.get('language') ?? 'hi';
        if (!language(selected) || query.getAll('language').length > 1 || [...query.keys()].some(key => key !== 'language')) return reply(res, 422, 'Select English, Hindi, or Kannada.');
        if (!inputWav(raw)) return reply(res, 422, 'Record a complete mono 16 kHz, 16-bit PCM WAV message.');
        path = '/v1/speech/transcribe?language=' + selected;
        payload = new Uint8Array(raw);
      } else {
        let body: unknown;
        try { body = JSON.parse(raw.toString('utf8')); } catch { return reply(res, 400, 'The dashboard question is not valid JSON.'); }
        if (!record(body) || Object.keys(body).some(key => !['text', 'language', 'snapshot', 'mode', 'include_greeting'].includes(key)) || !language(body.language ?? 'hi') || !validSnapshot(body.snapshot)) return reply(res, 422, 'Check the question, language, and dashboard snapshot, then try again.');
        if ((body.mode !== undefined && body.mode !== 'ask' && body.mode !== 'welcome') || (body.include_greeting !== undefined && typeof body.include_greeting !== 'boolean')) return reply(res, 422, 'Check the assistant mode and greeting preference.');
        answerMode = body.mode === 'welcome' ? 'welcome' : 'ask';
        if (answerMode === 'ask' ? !shortText(body.text, 2000) : body.text !== undefined && body.text !== '') return reply(res, 422, 'Ask a question, or request a welcome without question text.');
        originalTranscript = answerMode === 'ask' ? body.text as string : '';
        payload = JSON.stringify({ text: originalTranscript, language: body.language ?? 'hi', snapshot: body.snapshot, ...(body.mode === undefined ? {} : { mode: body.mode }), ...(body.include_greeting === undefined ? {} : { include_greeting: body.include_greeting }) });
      }
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      const disconnect = () => { if (!res.writableEnded) controller.abort(); };
      res.once('close', disconnect);
      try {
        const upstream = await fetchImpl(BACKEND + path, { method: 'POST', headers: { Authorization: `Bearer ${apiKey.trim()}`, 'Content-Type': type }, body: payload, signal: controller.signal, redirect: 'error' });
        if (!upstream.ok) {
          await upstream.body?.cancel();
          if ([401, 403].includes(upstream.status)) return reply(res, 503, 'The local voice connection was rejected. Check the dashboard and backend OPERATOR_API_KEY configuration.');
          if (upstream.status === 413) return reply(res, 413, tooLarge);
          if (upstream.status === 422) return reply(res, 422, transcribe ? 'Record your question again in English, Hindi, or Kannada.' : 'Refresh the dashboard data and ask your question again.');
          if (upstream.status === 429) return reply(res, 429, 'Voice is at its usage limit. Please try again later.');
          if (upstream.status === 504) return reply(res, 504, 'The voice service timed out. Please try again.');
          return reply(res, 502, 'OpenAI could not complete the voice request. Check backend configuration and model access.');
        }
        let body: unknown;
        try { body = await boundedJson(upstream); }
        catch {
          if (controller.signal.aborted) throw new Error('Timed out');
          return reply(res, 502, 'The local voice service returned an invalid response. Please try again.');
        }
        if (!record(body) || !shortText(body.text, 2000) || !language(body.language)) return reply(res, 502, 'The voice service returned no usable answer. Record a shorter question.');
        if (transcribe) return jsonReply(res, { text: body.text, language: body.language });
        if (body.source !== 'dashboard' || typeof body.demo !== 'boolean' || typeof body.topic !== 'string' || !TOPICS.includes(body.topic) || !record(body.period) || !date(body.period.start) || !date(body.period.end) || body.period.start > body.period.end || !date(body.snapshot_date) || body.bank_verified !== false || body.read_only !== true) return reply(res, 502, 'The dashboard assistant returned an invalid answer. Please try again.');
        if (!shortText(body.original_transcript, 2000, true) || body.original_transcript !== originalTranscript || typeof body.route !== 'string' || !['answer', 'supplier_call', 'telegram_campaign'].includes(body.route)) return reply(res, 502, 'The dashboard assistant returned an invalid routing response. Please try again.');
        let handoff = null;
        if (body.route === 'supplier_call' || body.route === 'telegram_campaign') {
          if (answerMode !== 'ask' || body.topic !== body.route || !record(body.handoff) || !keys(body.handoff, ['kind', 'language', 'original_transcript']) || body.handoff.kind !== body.route || body.handoff.language !== body.language || body.handoff.original_transcript !== originalTranscript) return reply(res, 502, 'The request could not be passed on unchanged. Please try again.');
          handoff = { kind: body.route, language: body.language, original_transcript: originalTranscript };
        } else if (body.handoff !== null || ['supplier_call', 'telegram_campaign'].includes(body.topic)) return reply(res, 502, 'The dashboard assistant returned an invalid routing response. Please try again.');
        return jsonReply(res, { text: body.text.trim(), language: body.language, source: 'dashboard', demo: body.demo, topic: body.topic, period: { start: body.period.start, end: body.period.end }, snapshot_date: body.snapshot_date, bank_verified: false, read_only: true, route: body.route, original_transcript: originalTranscript, handoff });
      } catch {
        if (!res.destroyed) reply(res, controller.signal.aborted ? 504 : 503, controller.signal.aborted ? 'The voice service timed out. Please try again.' : 'Cannot reach the local backend. Start the Operator OS server on 127.0.0.1:8000, then try again.');
      } finally { clearTimeout(timer); res.off('close', disconnect); }
    }
  };
}
