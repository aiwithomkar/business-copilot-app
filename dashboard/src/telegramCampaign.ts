export type CampaignLanguage = 'en' | 'hi' | 'kn';
export type CampaignStatus = 'preparing' | 'needs_details' | 'no_subscribers' | 'draft' | 'queued' | 'in_progress' | 'completed' | 'completed_with_issues';
export type DeliveryCounts = { pending: number; sending: number; sent: number; failed: number; delivery_unknown: number; cancelled: number; total: number };
export type TelegramCampaign = { id: string; title: string; text: string; created_at: string; launched_at: string | null; status: 'draft' | 'queued' | 'in_progress' | 'completed' | 'completed_with_issues'; recipient_count: number; delivery_counts: DeliveryCounts };
export type VoiceCampaignResult = { request_key: string; campaign: TelegramCampaign | null; status: CampaignStatus; text: string; language: CampaignLanguage; bot_username: string | null; eligible_phone_count: number; subscribed_customer_count: number };
export type CampaignReference = { key: string; status: CampaignStatus | 'unresolved'; original_transcript: string; language: CampaignLanguage; not_dispatched?: true };
export class CampaignRequestError extends Error {
  constructor(message: string, readonly notDispatched: boolean = false) { super(message); this.name = 'CampaignRequestError'; }
}
export const CAMPAIGN_STORAGE_KEY = 'business-copilot-telegram-campaign-v1';
export const CAMPAIGN_KEY = /^[A-Za-z0-9_-]{8,128}$/;
const statuses = new Set(['preparing', 'needs_details', 'no_subscribers', 'draft', 'queued', 'in_progress', 'completed', 'completed_with_issues']);
const campaignStatuses = new Set(['draft', 'queued', 'in_progress', 'completed', 'completed_with_issues']);
const deliveryKeys = ['pending', 'sending', 'sent', 'failed', 'delivery_unknown', 'cancelled'] as const;
const row = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown, max: number): value is string => typeof value === 'string' && !!value.trim() && value.length <= max;
const count = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0 && Number(value) <= 5000;
const language = (value: unknown): value is CampaignLanguage => value === 'en' || value === 'hi' || value === 'kn';

/** Whitelist only campaign content and aggregate delivery data; never customer details. */
export function campaignResult(value: unknown, key: string): VoiceCampaignResult | null {
  if (!row(value) || value.request_key !== key || !CAMPAIGN_KEY.test(key) || !text(value.text, 2000) || !language(value.language) || typeof value.status !== 'string' || !statuses.has(value.status) || !count(value.eligible_phone_count) || !count(value.subscribed_customer_count) || value.subscribed_customer_count > value.eligible_phone_count || !(value.bot_username === null || (typeof value.bot_username === 'string' && /^[A-Za-z0-9_]{1,64}$/.test(value.bot_username)))) return null;
  let campaign: TelegramCampaign | null = null;
  if (value.campaign !== null) {
    const c = value.campaign;
    if (!row(c) || !text(c.id, 100) || !/^[A-Za-z0-9_-]+$/.test(c.id) || !text(c.title, 120) || !text(c.text, 4000) || !text(c.created_at, 50) || Number.isNaN(Date.parse(c.created_at)) || !(c.launched_at === null || (text(c.launched_at, 50) && !Number.isNaN(Date.parse(c.launched_at)))) || typeof c.status !== 'string' || !campaignStatuses.has(c.status) || !count(c.recipient_count) || !row(c.delivery_counts)) return null;
    const raw = c.delivery_counts;
    if (!deliveryKeys.every(k => count(raw[k])) || !count(raw.total) || deliveryKeys.reduce((n, k) => n + Number(raw[k]), 0) !== raw.total) return null;
    if (c.launched_at === null ? c.status !== 'draft' || c.recipient_count !== 0 || raw.total !== 0 : c.status === 'draft' || c.recipient_count !== raw.total || raw.total === 0) return null;
    if (c.status === 'completed' && (raw.sent !== raw.total || raw.total === 0)) return null;
    const counts = Object.fromEntries([...deliveryKeys, 'total'].map(k => [k, raw[k]])) as DeliveryCounts;
    campaign = { id: c.id, title: c.title, text: c.text, created_at: c.created_at, launched_at: c.launched_at as string | null, status: c.status as TelegramCampaign['status'], recipient_count: c.recipient_count, delivery_counts: counts };
  }
  if (['queued', 'in_progress', 'completed', 'completed_with_issues'].includes(value.status) && (!campaign || campaign.status !== value.status)) return null;
  if (value.status === 'no_subscribers' && (!campaign || campaign.status !== 'draft')) return null;
  if (value.status === 'needs_details' && campaign !== null) return null;
  if (value.status === 'preparing' && campaign !== null && (campaign.status !== 'draft' || campaign.launched_at !== null)) return null;
  return { request_key: key, campaign, status: value.status as CampaignStatus, text: value.text, language: value.language, bot_username: value.bot_username as string | null, eligible_phone_count: value.eligible_phone_count, subscribed_customer_count: value.subscribed_customer_count };
}

export function readCampaignReference(): CampaignReference | null {
  try {
    const value = JSON.parse(localStorage.getItem(CAMPAIGN_STORAGE_KEY) || 'null');
    if (!row(value) || typeof value.key !== 'string' || !CAMPAIGN_KEY.test(value.key) || (value.status !== 'unresolved' && (typeof value.status !== 'string' || !statuses.has(value.status))) || !text(value.original_transcript, 2000) || !language(value.language)) return null;
    return { key: value.key, status: value.status as CampaignReference['status'], original_transcript: value.original_transcript, language: value.language, ...(value.not_dispatched === true && value.status === 'needs_details' ? { not_dispatched: true as const } : {}) };
  } catch { return null; }
}

export function rememberCampaignReference(value: CampaignReference) {
  const encoded = JSON.stringify(value);
  localStorage.setItem(CAMPAIGN_STORAGE_KEY, encoded);
  if (localStorage.getItem(CAMPAIGN_STORAGE_KEY) !== encoded) throw new Error('Enable browser storage before sending a campaign so its delivery can be checked without sending it twice.');
}

export function campaignUnresolved(reference: CampaignReference | null) {
  return !!reference && ['unresolved', 'preparing', 'queued', 'in_progress'].includes(reference.status);
}

export async function campaignRequest(key: string, options: { transcript?: string; language?: CampaignLanguage; signal?: AbortSignal } = {}): Promise<VoiceCampaignResult> {
  const dispatch = options.transcript !== undefined;
  if (!CAMPAIGN_KEY.test(key) || (dispatch && (!text(options.transcript, 2000) || !language(options.language)))) throw new Error('A saved campaign key and the exact spoken request are required.');
  const response = await fetch(`/api/telegram/voice-campaigns${dispatch ? '' : '/' + key}`, {
    method: dispatch ? 'POST' : 'GET', cache: 'no-store', signal: options.signal,
    ...(dispatch ? { headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key }, body: JSON.stringify({ original_transcript: options.transcript, language: options.language, confirmed: true }) } : {}),
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw new CampaignRequestError(row(body) && typeof body.detail === 'string' ? body.detail : 'Campaign delivery is unresolved. Check delivery before requesting another send.', dispatch && row(body) && body.not_dispatched === true && body.dispatch_unknown === false);
  const result = campaignResult(body, key);
  if (!result) throw new Error('The campaign response could not be verified. Check delivery before requesting another send.');
  return result;
}
